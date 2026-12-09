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
    CALENDAR_MANAGE,
    CALENDAR_MANAGE_FUNCTION as CALENDAR_MANAGE_FUNCTION,
    CALENDAR_MANAGE_TOOL as CALENDAR_MANAGE_TOOL,
    CALENDAR_MEETING_PROPOSE,
    CALENDAR_MEETING_PROPOSE_WITH_BATCH,
    CALENDAR_PROPOSE,
    CALENDAR_PROPOSE_FUNCTION as CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL as CALENDAR_PROPOSE_TOOL,
    CALENDAR_PROPOSE_WITH_BATCH,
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
    CHAT_INBOX,
    CHAT_INBOX_FUNCTION as CHAT_INBOX_FUNCTION,
    CHAT_INBOX_TOOL as CHAT_INBOX_TOOL,
    GROUP_DETAIL,
    GROUP_DETAIL_FUNCTION as GROUP_DETAIL_FUNCTION,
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
    TODO_MANAGE,
    TODO_MANAGE_FUNCTION as TODO_MANAGE_FUNCTION,
    TODO_MANAGE_TOOL as TODO_MANAGE_TOOL,
    TODO_PROPOSE,
    TODO_PROPOSE_FUNCTION as TODO_PROPOSE_FUNCTION,
    TODO_PROPOSE_TOOL as TODO_PROPOSE_TOOL,
    TODO_PROPOSE_WITH_BATCH,
)


FUNCTION = SELF_PROFILE.name
CALENDAR_ZONE = ZoneInfo("Asia/Shanghai")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_TOOLS_BY_ID = {
    tool.tool_id: tool
    for tool in (
        SELF_PROFILE, CONTACT_SEARCH, GROUP_SEARCH, GROUP_DETAIL, GROUP_MESSAGES, MESSAGE_SEARCH, CHAT_INBOX,
        MY_MENTIONS, UNREAD_CHATS, DOC_SEARCH, DOC_READ,
        CALENDAR_RANGE, CALENDAR_PROPOSE, CALENDAR_BATCH_CREATE, CALENDAR_UPDATE, CALENDAR_CANCEL,
        CALENDAR_MANAGE, TODO_LIST, TODO_PROPOSE, TODO_MANAGE,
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
                  todo_read_enabled=False, todo_write_enabled=False, todo_manage_enabled=False,
                  contact_search_enabled=False,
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

        tools = []
        if contact_search_enabled:
            tools.append(CONTACT_SEARCH)
        if group_search_enabled:
            tools.append(GROUP_SEARCH)
        if group_messages_enabled:
            # Cohesive chat surface: keyword search + unified inbox (@me / unread).
            # Raw C07 history remains internal for future Agent Loop summarization.
            tools.extend((MESSAGE_SEARCH, CHAT_INBOX))
        if doc_search_enabled:
            tools.extend((DOC_SEARCH, DOC_READ))
        if calendar_enabled:
            tools.append(CALENDAR_RANGE)
        if calendar_write_enabled:
            if meeting_invite_enabled:
                tools.append(CALENDAR_MEETING_PROPOSE_WITH_BATCH if form_card_enabled else CALENDAR_MEETING_PROPOSE)
            else:
                tools.append(CALENDAR_PROPOSE_WITH_BATCH if form_card_enabled else CALENDAR_PROPOSE)
            tools.append(CALENDAR_MANAGE)
        if todo_read_enabled:
            tools.append(TODO_LIST)
        if todo_write_enabled:
            tools.append(TODO_PROPOSE_WITH_BATCH if form_card_enabled else TODO_PROPOSE)
            if todo_manage_enabled:
                tools.append(TODO_MANAGE)

        if lookup_kind == "group":
            tools = [GROUP_SEARCH]
        elif lookup_kind == "person":
            tools = [CONTACT_SEARCH]
        elif not tools:
            # Expose self-profile diagnostic tool only when no workplace tools are enabled;
            # normal users can always run /whoami directly without spending an LLM tool slot.
            tools = [SELF_PROFILE]

        allowed_tools = {tool.name: tool.tool_id for tool in tools}
        if calendar_enabled and lookup_kind is None:
            # Accept the legacy today tool without advertising a second read schema.
            allowed_tools[CALENDAR_FUNCTION] = CALENDAR_TODAY_TOOL

        rules = [
            "Select at most ONE tool for the requester's own DingTalk data; never output personal data.",
            f"{time_note}.",
        ]
        if (calendar_write_enabled or todo_write_enabled) and lookup_kind is None:
            write_parts = [
                "Writes only draft confirmation/selection cards: use propose_* to create "
                "(`events`/`items` for 2-10 batch when supported) and manage_* directly to "
                "update/complete/reopen/cancel/delete (never call list_* first).",
            ]
            if calendar_write_enabled and meeting_invite_enabled:
                write_parts.append("Pass attendee_names directly to propose_my_calendar_event.")
            elif calendar_write_enabled:
                write_parts.append("Do not invite other people to calendar events.")
            if todo_write_enabled:
                write_parts.append("Do not assign todos to other people; skip if required title/time is missing.")
            rules.append(" ".join(write_parts))
        else:
            rules.append("For write actions, call no tool.")

        if contact_search_enabled and lookup_kind != "group":
            rules.append(
                "Use search_org_contacts for colleagues; call no tool for another person's calendar/todo/profile."
            )
        else:
            rules.append("For requests about another person, call no tool.")

        if group_messages_enabled and lookup_kind is None:
            group_hint = "Use search_visible_groups only to find groups. " if group_search_enabled else ""
            rules.append(
                f"{group_hint}Use check_my_chat_inbox for @me (kind='mentions') or unread (kind='unread'); "
                "use search_group_messages directly for keyword/sender search."
            )
        elif group_search_enabled and lookup_kind != "person":
            rules.append("Use search_visible_groups only to find groups, never for chat messages.")

        if doc_search_enabled and lookup_kind is None:
            rules.append(
                "Use search_my_docs to find/list docs; use read_my_doc_content directly for a doc title, "
                "alidocs.dingtalk.com URL, or in-doc keyword."
            )

        system_prompt = " ".join(rules)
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

    def extract_meeting_request(
        self, question: str, *, today: date | None = None, now: datetime | None = None,
    ) -> str | None:
        """Extract canonical calendar event fields (summary/time/options) for a server-resolved group meeting."""
        current_dt = now.astimezone(CALENDAR_ZONE) if isinstance(now, datetime) else datetime.now(CALENDAR_ZONE)
        reference_day = today if type(today) is date else current_dt.date()
        time_note = (
            f"Current Beijing date (Asia/Shanghai): {reference_day.isoformat()} ({WEEKDAYS[reference_day.weekday()]})"
            if type(today) is date
            else f"Current Beijing time (Asia/Shanghai): {current_dt.replace(microsecond=0).isoformat()} "
                 f"({WEEKDAYS[reference_day.weekday()]})"
        )
        system_prompt = (
            f"{time_note}. Extract the meeting title, date/time, and any explicitly mentioned location/description/"
            "reminder/online_meeting by calling propose_my_calendar_event. "
            "Attendees are already resolved by the server from the group chat, so ignore attendee wording and "
            "focus on extracting the event fields. If required start time or date is missing, call no tool."
        )
        allowed_tools = {CALENDAR_PROPOSE.name: CALENDAR_PROPOSE.tool_id}
        try:
            response = requests.post(
                self._url, headers={"Authorization": f"Bearer {self._key}"},
                allow_redirects=False, timeout=(3, 25), json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": question},
                    ],
                    "tools": [CALENDAR_PROPOSE.function_schema()],
                    "tool_choice": "auto", "parallel_tool_calls": False,
                    "max_completion_tokens": 512, "store": False,
                },
            )
            if response.status_code == 200:
                proposal = parse_tool_proposal(response.json(), allowed_tools)
                return proposal.calendar_request if proposal is not None else None
        except (requests.RequestException, ValueError):
            pass
        raise PlanningFailed("meeting request extraction unavailable")


def parse_tool_proposal(body, allowed_tools=None) -> ToolProposal | None:
    if allowed_tools is None:
        allowed_tools = {FUNCTION: SELF_PROFILE.tool_id}
    try:
        choice, = body["choices"]
        if choice.get("finish_reason") not in ("tool_calls", "stop"):
            raise PlanningFailed("unexpected model completion reason")
        message = choice["message"]
        calls = message.get("tool_calls") or []
        if not calls:
            return None
        call, = calls
        function = call["function"]
        if call.get("type") != "function" or function.get("name") not in allowed_tools:
            raise PlanningFailed("unexpected tool proposal")
        tool_id = allowed_tools[function["name"]]
        raw = function.get("arguments", "{}")
        arguments = json.loads(raw) if isinstance(raw, str) else raw
        tool = _TOOLS_BY_ID.get(tool_id)
        if tool is not None and tool.parse_arguments is not None:
            return tool.parse_arguments(arguments)
        if arguments != {}:
            raise PlanningFailed("unexpected tool arguments")
    except (KeyError, TypeError, ValueError):
        raise PlanningFailed("invalid model tool proposal") from None
    return ToolProposal(tool_id)
