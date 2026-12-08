"""Bounded Chat Completions tool selection for the opt-in model pilot."""

from datetime import date, datetime
import json
import os
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from eureka.tools.calendar_tools import (
    CALENDAR_BATCH_CREATE,
    CALENDAR_BATCH_CREATE_FUNCTION as CALENDAR_BATCH_CREATE_FUNCTION,
    CALENDAR_BATCH_CREATE_TOOL as CALENDAR_BATCH_CREATE_TOOL,
    CALENDAR_CANCEL,
    CALENDAR_CANCEL_FUNCTION as CALENDAR_CANCEL_FUNCTION,
    CALENDAR_CANCEL_TOOL as CALENDAR_CANCEL_TOOL,
    CALENDAR_FUNCTION,
    CALENDAR_MEETING_PROPOSE,
    CALENDAR_PROPOSE,
    CALENDAR_PROPOSE_FUNCTION as CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL as CALENDAR_PROPOSE_TOOL,
    CALENDAR_RANGE,
    CALENDAR_RANGE_FUNCTION as CALENDAR_RANGE_FUNCTION,
    CALENDAR_UPDATE,
    CALENDAR_UPDATE_FUNCTION as CALENDAR_UPDATE_FUNCTION,
    CALENDAR_UPDATE_TOOL as CALENDAR_UPDATE_TOOL,
)
from eureka.tools.doc_tools import (
    DOC_READ,
    DOC_READ_FUNCTION as DOC_READ_FUNCTION,
    DOC_SEARCH,
    DOC_SEARCH_FUNCTION as DOC_SEARCH_FUNCTION,
)
from eureka.tools.gateway import CALENDAR_TODAY_TOOL
from eureka.tools.group_tools import (
    GROUP_MESSAGES,
    GROUP_MESSAGES_FUNCTION as GROUP_MESSAGES_FUNCTION,
    GROUP_SEARCH,
    MESSAGE_SEARCH,
    MESSAGE_SEARCH_FUNCTION as MESSAGE_SEARCH_FUNCTION,
    MY_MENTIONS,
    UNREAD_CHATS,
    UNREAD_CHATS_FUNCTION as UNREAD_CHATS_FUNCTION,
    direct_lookup_kind,
)
from eureka.tools.profile_tools import (
    CONTACT_SEARCH,
    CONTACT_SEARCH_FUNCTION as CONTACT_SEARCH_FUNCTION,
    SELF_PROFILE,
)
from eureka.tools.proposals import ToolProposal as ToolProposal
from eureka.tools.todo_tools import (
    TODO_LIST,
    TODO_LIST_FUNCTION as TODO_LIST_FUNCTION,
    TODO_PROPOSE,
    TODO_PROPOSE_FUNCTION as TODO_PROPOSE_FUNCTION,
    TODO_PROPOSE_TOOL as TODO_PROPOSE_TOOL,
)


FUNCTION = SELF_PROFILE.name
CALENDAR_ZONE = ZoneInfo("Asia/Shanghai")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_TOOLS_BY_ID = {
    tool.tool_id: tool
    for tool in (
        SELF_PROFILE, CONTACT_SEARCH, GROUP_SEARCH, GROUP_MESSAGES, MESSAGE_SEARCH, MY_MENTIONS,
        UNREAD_CHATS, DOC_SEARCH, DOC_READ,
        CALENDAR_RANGE, CALENDAR_PROPOSE, CALENDAR_BATCH_CREATE, CALENDAR_UPDATE, CALENDAR_CANCEL,
        TODO_LIST, TODO_PROPOSE,
    )
}


class PlanningFailed(Exception):
    """The model could not produce a validated tool proposal."""


class ChatPlanner:
    def __init__(self, url, model, key):
        address = urlsplit(url)
        if (address.scheme != "https" or not address.hostname or address.username is not None
                or address.password is not None or address.query or address.fragment
                or not address.path.endswith("/chat/completions")):
            raise ValueError("invalid model endpoint")
        if not model.strip() or not key.strip():
            raise ValueError("model name and credential are required")
        self._url = url
        self._model = model
        self._key = key

    @classmethod
    def from_env(cls):
        return cls(os.environ["MODEL_CHAT_COMPLETIONS_URL"], os.environ["MODEL_NAME"],
                   os.environ["MODEL_API_KEY"])

    def select_tool(self, question, *, calendar_enabled=False):
        proposal = self.plan_tool(question, calendar_enabled=calendar_enabled)
        return proposal.tool_id if proposal is not None else None

    def plan_tool(self, question, *, calendar_enabled=False, calendar_write_enabled=False,
                  todo_read_enabled=False, todo_write_enabled=False, contact_search_enabled=False,
                  meeting_invite_enabled=False, group_search_enabled=False, group_messages_enabled=False,
                  doc_search_enabled=False, form_card_enabled=False, today: date | None = None,
                  now: datetime | None = None) -> ToolProposal | None:
        lookup_kind = direct_lookup_kind(question)
        if (lookup_kind == "group" and not group_search_enabled
                or lookup_kind == "person" and not contact_search_enabled):
            return None
        current_dt = now.astimezone(CALENDAR_ZONE) if isinstance(now, datetime) else datetime.now(CALENDAR_ZONE)
        reference_day = today if type(today) is date else current_dt.date()
        time_note = (
            f"Current Beijing date (Asia/Shanghai): {reference_day.isoformat()} ({WEEKDAYS[reference_day.weekday()]})"
            if type(today) is date
            else f"Current Beijing time (Asia/Shanghai): {current_dt.replace(microsecond=0).isoformat()} "
                 f"({WEEKDAYS[reference_day.weekday()]})"
        )
        tools = [SELF_PROFILE]
        if contact_search_enabled:
            tools.append(CONTACT_SEARCH)
        if group_search_enabled:
            tools.append(GROUP_SEARCH)
        if group_messages_enabled:
            # Expose cohesive C08 keyword message search, C16 @me mentions, and C16 unread chats;
            # keep C07 raw history internal for future summarization/loop.
            tools.extend((MESSAGE_SEARCH, MY_MENTIONS, UNREAD_CHATS))
        if doc_search_enabled:
            tools.extend((DOC_SEARCH, DOC_READ))
        if calendar_enabled:
            tools.append(CALENDAR_RANGE)
        if calendar_write_enabled:
            tools.append(CALENDAR_MEETING_PROPOSE if meeting_invite_enabled else CALENDAR_PROPOSE)
            if form_card_enabled:
                tools.append(CALENDAR_BATCH_CREATE)
            tools.extend((CALENDAR_UPDATE, CALENDAR_CANCEL))
        if todo_read_enabled:
            tools.append(TODO_LIST)
        if todo_write_enabled:
            tools.append(TODO_PROPOSE)
        if lookup_kind == "group":
            tools = [GROUP_SEARCH]
        elif lookup_kind == "person":
            tools = [CONTACT_SEARCH]

        allowed_tools = {tool.name: tool.tool_id for tool in tools}
        if calendar_enabled and lookup_kind is None:
            # Accept the legacy today tool without advertising a second read schema.
            allowed_tools[CALENDAR_FUNCTION] = CALENDAR_TODAY_TOOL
        batch_create_hint = (
            "To create 1 event call propose_my_calendar_event; to create 2-10 events in one request call "
            "propose_my_calendar_batch_create. "
            if (calendar_write_enabled and form_card_enabled)
            else ""
        )
        invite_rule = (
            "To schedule a meeting inviting organization colleagues, call propose_my_calendar_event DIRECTLY with "
            "`attendee_names` (do NOT call search_org_contacts first; the server resolves names, handles homonyms, "
            "and checks freebusy). Do not call propose_my_todo when assigning other people, and do not create an event/todo "
            "without required title/time. "
            if (calendar_write_enabled and meeting_invite_enabled)
            else "Do not call write tools when inviting/assigning other people, or when creating a new event/todo without required title/time. "
        )
        write_rule = (
            "You execute ONLY ONE tool call per message (there is no follow-up turn). "
            "Write-proposal tools only generate a confirmation draft and never execute directly; "
            f"{batch_create_hint}"
            "for modifying or cancelling one or multiple existing calendar events, call propose_my_calendar_update or "
            "propose_my_calendar_cancel DIRECTLY (never call list_my_calendar_events first, because the server looks up "
            "matching events and shows a selectable card — even when the user says '取消明天的会议', '把明天的日程都延后1小时', "
            "or '把明天的日程地点都改到A会议室' without an exact title). "
            f"{invite_rule}"
            if (calendar_write_enabled or todo_write_enabled) and lookup_kind is None
            else "For write actions, do not call any tool. "
        )
        other_person_rule = (
            "You may call search_org_contacts to look up a colleague in the current organization directory by name; "
            "for calendar, todo, or self-profile requests about another person, do not call any tool. "
            if contact_search_enabled and lookup_kind != "group"
            else "For requests about another person, do not call any tool. "
        )
        if group_messages_enabled and lookup_kind is None:
            search_hint = (
                "For actual DingTalk @mentions of the requester (e.g. '今天谁@了我'), use list_my_mentions DIRECTLY. "
                "For listing conversations that currently have unread messages (e.g. '我有哪些未读消息', '看看未读会话', "
                "'排除免打扰查未读群聊'), use list_unread_chats DIRECTLY. "
                "Do not use message tools to infer structured @mentions of other people. "
                "For a literal search for text containing '@', use keyword search. "
                "Otherwise use search_group_messages DIRECTLY to find specific chat/group "
                "messages by keyword, topic, sender, group, or date (NEVER call search_visible_groups or search_org_contacts "
                "first — the server resolves group names and filters senders automatically). "
                "Extract a concise keyword and omit group_name/sender_name/dates unless mentioned. "
            )
            group_rule = (
                f"Use search_visible_groups ONLY if the user explicitly asks to find a group by name without searching messages. {search_hint}"
                if group_search_enabled
                else search_hint
            )
        elif group_search_enabled and lookup_kind != "person":
            group_rule = (
                "Use search_visible_groups if the user asks to find a group by name. "
                "For requests to read, search, or summarize chat messages, do not call any tool. "
            )
        else:
            group_rule = ""
        if doc_search_enabled and lookup_kind is None:
            doc_rule = (
                "Use search_my_docs when the user wants to find or list their visible DingTalk documents/files "
                "(omit keyword for recently visited/edited docs, setting recent_mode='edited' when asking for edited docs). "
                "Use read_my_doc_content DIRECTLY when the user asks to read, view, or search inside a specific "
                "DingTalk document by title OR pasted alidocs.dingtalk.com URL (do NOT call search_my_docs first; "
                "pass optional `keyword` to locate passages inside that document). "
            )
        else:
            doc_rule = ""
        system_prompt = (
            "Select an available tool for the requester's own DingTalk data. "
            f"{time_note}. "
            f"{write_rule}"
            f"{other_person_rule}"
            f"{group_rule}"
            f"{doc_rule}"
            "Do not answer with personal information."
        )
        try:
            response = requests.post(
                self._url, headers={"Authorization": f"Bearer {self._key}"},
                allow_redirects=False, timeout=(3, 25), json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": question},
                    ],
                    "tools": [tool.function_schema() for tool in tools],
                    "tool_choice": "auto", "parallel_tool_calls": False,
                    "max_completion_tokens": 1024, "store": False,
                },
            )
            if response.status_code == 200:
                return parse_tool_proposal(response.json(), allowed_tools)
        except (requests.RequestException, ValueError):
            pass
        raise PlanningFailed("model tool selection unavailable")


def parse_tool_proposal(body, allowed_tools=None) -> ToolProposal | None:
    if allowed_tools is None:
        allowed_tools = {FUNCTION: SELF_PROFILE.tool_id}
    try:
        choice, = body["choices"]
        message = choice["message"]
        calls = message.get("tool_calls", [])
        if choice["finish_reason"] == "stop" and not calls:
            return None
        call, = calls
        if choice["finish_reason"] != "tool_calls" or call["type"] != "function":
            raise ValueError
        function = call["function"]
        name = function["name"]
        if name not in allowed_tools:
            raise ValueError
        arguments = json.loads(function["arguments"])
        tool_id = allowed_tools[name]
        tool = _TOOLS_BY_ID.get(tool_id)
        if tool is not None and tool.parse_arguments is not None:
            return tool.parse_arguments(arguments)
        if arguments != {}:
            raise ValueError
        return ToolProposal(tool_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanningFailed("invalid model tool proposal") from None


def parse_tool_choice(body, allowed_tools=None):
    proposal = parse_tool_proposal(body, allowed_tools)
    return proposal.tool_id if proposal is not None else None
