"""Unified dynamic and progressive tool disclosure for private and group Agent Loops.

Controls *model visibility* strictly from trusted server context (`RequestContext`),
enabled capabilities, and observed loop state (`AgentState`). Tool Gateway still
enforces independent authorization, scope, and revocation checks on every call.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from eureka.tasks.group_intent import (
    GROUP_ENTITY_TYPES,
    GROUP_HANDOFF_REASONS,
    GROUP_REPLY_REASONS,
    MAX_GROUP_HISTORY_DAYS,
    MAX_SEARCH_KEYWORDS,
)
from eureka.tasks.quoted_write import QUOTE_WRITE_ACTIONS
from eureka.tools.ask_user_question import ASK_USER_QUESTION
from eureka.tools.context_tools import MESSAGE_TODO, READ_PROGRESS
from eureka.tools.domain_tools import admitted_domains, enable_tools_tool
from eureka.tools.calendar_tools import (
    CALENDAR_BATCH_CREATE,
    CALENDAR_BATCH_CREATE_TOOL,
    CALENDAR_CANCEL_TOOL,
    CALENDAR_MANAGE, calendar_manage_tool,
    CALENDAR_MEETING_PROPOSE,
    CALENDAR_MEETING_PROPOSE_WITH_BATCH,
    CALENDAR_PROPOSE,
    CALENDAR_PROPOSE_TOOL,
    CALENDAR_PROPOSE_WITH_BATCH,
    CALENDAR_RANGE,
    CALENDAR_UPDATE,
    CALENDAR_UPDATE_TOOL,
    quoted_calendar_tool,
)
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH, doc_read_tool, with_recent_documents
from eureka.tools.video_meetings import VIDEO_JOIN, VIDEO_LIST
from eureka.tools.group_tools import (
    BOUND_GROUP_DETAIL,
    BOUND_GROUP_MESSAGES,
    BOUND_MESSAGE_SEARCH,
    CHAT_INBOX,
    GROUP_DETAIL,
    GROUP_MESSAGES,
    GROUP_SEARCH,
    MESSAGE_SEARCH,
)
from eureka.tools.profile_tools import CONTACT_DETAIL, CONTACT_SEARCH, SELF_PROFILE
from eureka.tools.proposals import ModelTool
from eureka.tools.todo_tools import (
    TODO_LIST,
    TODO_MANAGE,
    TODO_MANAGE_TOOL,
    TODO_PROPOSE_TOOL,
    todo_creation_tools,
    todo_assignment_tool,
)

if TYPE_CHECKING:
    from eureka.agent.runtime import AgentState
    from eureka.tasks.request_context import RequestContext

WRITE_TOOL_IDS = frozenset({
    CALENDAR_PROPOSE_TOOL,
    CALENDAR_BATCH_CREATE_TOOL,
    CALENDAR_UPDATE_TOOL,
    CALENDAR_CANCEL_TOOL,
    TODO_PROPOSE_TOOL,
    TODO_MANAGE_TOOL,
})


def group_search_slot_properties() -> dict:
    """Shared JSON Schema properties for current-group structured message search."""
    return {
        "keywords": {
            "type": "array",
            "maxItems": MAX_SEARCH_KEYWORDS,
            "items": {"type": "string"},
            "description": (
                "Core search keywords split by semantics, stripping conversational wrappers "
                "(e.g. '搜本群'/'找一下'/'关于'/'的内容'/'的消息'). Preserve full semantic terms "
                "even if part of the sentence has quotes. When only an entity is requested, omit category words "
                "like '邮箱' and use [] with entity_type. An empty list requires another structured filter."
            ),
        },
        "fallback_keyword": {
            "type": "string",
            "description": (
                "OPTIONAL. Only when the primary keyword is long or very specific (e.g. '柠檬茶' or '上线发布流程'), "
                "provide ONE broader 2-4 char fallback term (e.g. '柠檬' or '上线') distinct from keywords for 0-hit fallback."
            ),
        },
        "sender_name": {
            "type": "string",
            "description": (
                "OPTIONAL. Sender name/nickname ONLY if the user specifies who sent the message "
                "('张三发的/说的'). Put people prefixed by @, mentioned, or assigned a task in keywords, "
                "never sender_name. E.g. '找 @张三 处理的报错' => keywords ['张三','报错']."
            ),
        },
        "msg_type": {
            "type": "string",
            "enum": ["all", "file", "image", "link"],
            "description": (
                "Message carrier type. Set file/image/link ONLY when explicitly looking for files/PDFs, "
                "images/screenshots, or links/URLs; otherwise 'all'."
            ),
        },
        "start_date": {
            "type": "string",
            "description": "OPTIONAL inclusive Beijing start date YYYY-MM-DD. OMIT if user did not mention time.",
        },
        "end_date": {
            "type": "string",
            "description": "OPTIONAL inclusive Beijing end date YYYY-MM-DD. OMIT when the range ends at the present time.",
        },
        "sort_by": {
            "type": "string",
            "enum": ["relevance", "latest"],
            "description": "Use 'latest' when user asks for '最新/最近一次/刚才'; otherwise 'relevance'.",
        },
        "mention_me": {
            "type": "boolean",
            "description": "True only for messages that @mention the requesting employee ('@我').",
        },
        "entity_type": {
            "type": "string",
            "enum": list(GROUP_ENTITY_TYPES),
            "description": (
                "Match actual email addresses, phone numbers, URLs or codes in messages. "
                "E.g. '找小林昨天发的邮箱' => sender_name='小林', entity_type='email', keywords=[]."
            ),
        },
    }


def disclose_private_tools(
    *,
    calendar_enabled: bool = False,
    calendar_write_enabled: bool = False,
    todo_read_enabled: bool = False,
    todo_write_enabled: bool = False,
    todo_manage_enabled: bool = False,
    contact_search_enabled: bool = False,
    meeting_invite_enabled: bool = False,
    group_search_enabled: bool = False,
    group_messages_enabled: bool = False,
    doc_search_enabled: bool = False,
    doc_summary_enabled: bool = False,
    form_card_enabled: bool = False,
    conditional_calendar: bool = False,
    calendar_context_dates=None,
    session=None,
) -> list[ModelTool]:
    """Disclose Step-0 private-chat tools purely from capabilities & trusted state (no regex pre-routing).

    `read_group_messages` (raw C07 history) is intentionally omitted here and progressively disclosed
    in `disclose_group_followup_tools` only after `search_visible_groups` verifies a single group.
    """
    if calendar_context_dates is not None:
        if not calendar_write_enabled:
            return []
        return [CALENDAR_UPDATE]
    if conditional_calendar:
        return [CALENDAR_RANGE] if calendar_enabled else []

    tools: list[ModelTool] = []
    if contact_search_enabled:
        tools.append(CONTACT_SEARCH)
    if group_search_enabled:
        tools.append(GROUP_SEARCH)
    if group_messages_enabled:
        # Progressive disclosure: expose keyword search + inbox on step 0;
        # raw/summarized C07 history unlocks in step 2 once a group is resolved.
        tools.extend((MESSAGE_SEARCH, CHAT_INBOX))
    if doc_search_enabled:
        doc_read = (
            with_recent_documents(session.document_count, summarize_enabled=doc_summary_enabled)
            if session and getattr(session, "document_count", 0)
            else doc_read_tool(summarize_enabled=doc_summary_enabled)
        )
        tools.extend((DOC_SEARCH, doc_read))
    if calendar_enabled:
        tools.append(CALENDAR_RANGE)
    if calendar_write_enabled:
        tools.append(CALENDAR_MEETING_PROPOSE if meeting_invite_enabled else CALENDAR_PROPOSE)
        tools.append(calendar_manage_tool(meeting_invite_enabled and contact_search_enabled))
    if todo_read_enabled:
        tools.append(TODO_LIST)
    if todo_write_enabled:
        tools.extend(todo_creation_tools(contact_search_enabled, form_card_enabled))
        if todo_manage_enabled:
            tools.append(TODO_MANAGE)
    return tools or [SELF_PROFILE]


def disclose_group_followup_tools(*, group_messages_enabled: bool) -> list[ModelTool]:
    """Progressively disclose server-bound group tools AFTER a single visible group has been verified."""
    if not group_messages_enabled:
        return []
    return [BOUND_GROUP_MESSAGES, BOUND_GROUP_DETAIL, BOUND_MESSAGE_SEARCH]


def disclose_deferred_step0_tools(caps) -> list[ModelTool] | None:
    """Return Step-0 deferred-loading tools (`enable_tools` + `ask_user_question`) when 2+ domains are admitted.

    Returns None when the requester has 0 or 1 admitted domain so single-domain users skip the extra hop.
    """
    domains = admitted_domains(caps)
    if len(domains) < 2:
        return None
    return [enable_tools_tool(domains), ASK_USER_QUESTION]


def domain_guidance(domains, caps) -> str:
    """Return compact domain-specific instructions ONLY for currently unlocked domains."""
    active = set(domains)
    parts: list[str] = []
    if "calendar" in active and getattr(caps, "calendar_write_enabled", False):
        if getattr(caps, "meeting_invite_enabled", False):
            parts.append("Calendar writes require confirmation; pass attendee_names directly to propose_my_calendar_event, use manage_my_calendar_events directly for changes.")
        else:
            parts.append("Calendar writes require confirmation; do not invite other people.")
    if "todo" in active and getattr(caps, "todo_write_enabled", False):
        if getattr(caps, "contact_search_enabled", False):
            parts.append("Use propose_my_todo for self only, propose_assigned_todo for named colleagues, "
                         "and manage_my_todos for changes. Never substitute self for named recipients.")
        else:
            parts.append("Todo writes require confirmation; do not assign todos to other people.")
    if "contacts" in active:
        parts.append(
            "Use search_org_contacts for colleague lookups; for a standalone contact lookup, stop after "
            "search_org_contacts returns results (even with multiple matches) instead of calling ask_user_question; "
            "never read another person's calendar/todo/profile."
        )
    if "messages" in active:
        parts.append(
            "Use search_visible_groups before reading a named group history without keywords; "
            "use check_my_chat_inbox for @me (kind='mentions') or unread (kind='unread'); "
            "use search_group_messages directly for keyword/topic search (requires non-empty keyword)."
        )
    if "docs" in active:
        doc_hint = "Use search_my_docs to find/list docs; use read_my_doc_content directly for a doc title, URL, or in-doc keyword."
        if getattr(caps, "doc_summary_enabled", False):
            doc_hint += " Set summarize=true (and optional focus) when the user asks to summarize a document."
        parts.append(doc_hint)
    if "write_progress" in active:
        parts.append("Call read_write_progress ONLY for explicit status/progress inquiries on a submitted write or confirmation card.")
    return " ".join(parts)


def disclose_loop_followup_tools(
    caps,
    *,
    verified_group_count: int = 0,
    has_history_groups: bool = False,
    verified_doc_count: int = 0,
    allow_writes: bool = True,
    allow_clarify: bool = True,
    source_group_bound: bool = False,
    unlocked_domains=None,
    allow_enable_tools: bool = False,
    split_calendar_batch: bool = False,
    contact_detail_enabled: bool = False,
) -> list[ModelTool]:
    """Disclose admitted next-step tools for the unified Agent Loop (no hardcoded pairwise rules).

    When `unlocked_domains` is provided (application-layer deferred loading), only tools in those
    unlocked domains are exposed, alongside `enable_tools` for any remaining locked admitted domains
    so the model can freely pivot or compose across domains mid-loop.
    """
    tools: list[ModelTool] = []
    seen_names: set[str] = set()
    active_domains = None if unlocked_domains is None else set(unlocked_domains)

    def domain_open(name: str) -> bool:
        return active_domains is None or name in active_domains

    def add(tool: ModelTool):
        if tool.name not in seen_names:
            seen_names.add(tool.name)
            tools.append(tool)

    # 1. Group/message tools progressively unlocked by verified group state.
    if domain_open("messages"):
        if caps.group_messages_enabled:
            if verified_group_count == 1:
                for tool in (BOUND_GROUP_MESSAGES, BOUND_GROUP_DETAIL, BOUND_MESSAGE_SEARCH):
                    add(tool)
            elif verified_group_count > 1 or has_history_groups:
                for tool in (GROUP_MESSAGES, GROUP_DETAIL, MESSAGE_SEARCH):
                    add(tool)
            else:
                add(MESSAGE_SEARCH)
            add(CHAT_INBOX)
        if caps.group_search_enabled and verified_group_count != 1:
            add(GROUP_SEARCH)

    # 2. Other admitted read domains.
    if domain_open("contacts") and caps.contact_search_enabled:
        add(CONTACT_SEARCH)
        if contact_detail_enabled:
            add(CONTACT_DETAIL)
    if domain_open("docs") and caps.doc_search_enabled:
        doc_summary = bool(getattr(caps, "doc_summary_enabled", False))
        add(DOC_SEARCH)
        add(
            with_recent_documents(verified_doc_count, summarize_enabled=doc_summary)
            if verified_doc_count > 0
            else doc_read_tool(summarize_enabled=doc_summary)
        )
    if domain_open("calendar") and caps.calendar_enabled:
        add(CALENDAR_RANGE)
        add(VIDEO_LIST)
        add(VIDEO_JOIN)
    if domain_open("todo") and caps.todo_read_enabled:
        add(TODO_LIST)

    # 3. Admitted write-proposal tools (calling any exits loop immediately for confirmation card).
    if allow_writes:
        if domain_open("calendar") and caps.calendar_write_enabled:
            if source_group_bound:
                add(quoted_calendar_tool(meeting_invite_enabled=caps.meeting_invite_enabled))
            else:
                add(CALENDAR_MEETING_PROPOSE if caps.meeting_invite_enabled else CALENDAR_PROPOSE)
                if split_calendar_batch and caps.form_card_enabled:
                    add(CALENDAR_BATCH_CREATE)
            add(calendar_manage_tool(caps.meeting_invite_enabled and caps.contact_search_enabled))
        if domain_open("todo") and caps.todo_write_enabled:
            if source_group_bound:
                add(todo_assignment_tool(group_bound=True))
            else:
                for tool in todo_creation_tools(caps.contact_search_enabled, caps.form_card_enabled):
                    add(tool)
            if caps.todo_manage_enabled:
                add(TODO_MANAGE)
            if active_domains is not None and caps.group_messages_enabled:
                add(MESSAGE_TODO)

    # 4. Write-progress lookup (only when explicitly unlocked in deferred mode).
    if active_domains is not None and "write_progress" in active_domains and (
        caps.calendar_write_enabled or caps.todo_write_enabled
    ):
        add(READ_PROGRESS)

    # 5. Interactive clarification tool (calling exits loop to ask the user).
    if allow_clarify:
        add(ASK_USER_QUESTION)

    # 6. Incremental domain activation for any still-locked admitted domains.
    if allow_enable_tools and active_domains is not None:
        remaining = tuple(d for d in admitted_domains(caps) if d not in active_domains)
        if remaining:
            add(enable_tools_tool(remaining, additional=True))

    return tools


def disclose_group_chat_tools(*, has_quote: bool = False, private: bool = False) -> list[dict]:
    """Disclose bound-current-group action schemas for group chat (and bound-group DM resume).

    Because the server already knows `source_group_id`, `search_visible_groups` is omitted
    and current-group history/search/detail tools are disclosed immediately.
    """
    tools: list[dict] = []
    if has_quote:
        tools.append({
            "type": "function",
            "function": {
                "name": "summarize_quote",
                "description": (
                    "Summarize the specific message that the user replied to / quoted in this group chat "
                    "(e.g. '总结一下', '总结这条消息', '再精简成 3 条', '这段话什么意思'), "
                    "including an explicitly quoted previous Eureka reply."
                ),
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        })

    tools.extend([
        {
            "type": "function",
            "function": {
                "name": "summarize_group_history",
                "description": (
                    "Summarize recent discussion/messages in THIS current group chat over a Beijing date range "
                    f"(up to {MAX_GROUP_HISTORY_DAYS} days), e.g. '总结本群今天的讨论', '帮我总结一下今天本群的讨论', "
                    "'概括这个群最近3天的消息'. Set last_24_hours=true for an explicit rolling '近24小时' range. "
                    "For '本周' or when no time is mentioned, omit the range (server defaults to this week). "
                    "Do NOT use for keyword/sender/file search (use search_group_messages), "
                    "or for other groups / personal summaries (use handoff_to_private)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "start_date": {
                            "type": "string",
                            "description": "OPTIONAL inclusive Beijing start date YYYY-MM-DD. OMIT if unspecified.",
                        },
                        "end_date": {
                            "type": "string",
                            "description": "OPTIONAL inclusive Beijing end date YYYY-MM-DD. OMIT for a range through now.",
                        },
                        "last_24_hours": {
                            "type": "boolean",
                            "description": "Use only for an explicit rolling last 24 hours, without start_date or end_date.",
                        },
                    },
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_group_messages",
                "description": (
                    "Search or locate specific messages, files, images, links, announcements, meeting minutes, "
                    "or someone's remarks strictly inside THIS current group chat (e.g. '搜本群关于柠檬的内容', "
                    "'搜一下大家昨天开会的纪要', '搜一下本群管理员昨天发的公告', '张三这周发过什么文件'). "
                    "Use this for searching PAST meeting notes or messages sent by admins/members — NEVER "
                    "schedule_whole_group_meeting or read_group_detail."
                ),
                "parameters": {
                    "type": "object",
                    "properties": group_search_slot_properties(),
                    "required": ["keywords", "msg_type", "sort_by"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_group_detail",
                "description": (
                    "Read metadata (title, owner, member count) and the member list of THIS current group chat "
                    "(e.g. '本群有哪些人', '查本群群主和管理员', '这个群有多少人'). "
                    "Do NOT use when searching messages sent by an admin or member (use search_group_messages)."
                ),
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "schedule_whole_group_meeting",
                "description": (
                    "Schedule / invite ALL members of THIS current group to a NEW meeting or calendar event "
                    "(e.g. '明天下午3点给群里所有人拉个交流会', '邀请本群全体成员参加评审会'). "
                    "Do NOT use for searching past meeting minutes (use search_group_messages), rescheduling/"
                    "canceling meetings, or inviting only specific named colleagues (use handoff_to_private). "
                    "Extract event fields if present; omit missing fields for private clarification."
                ),
                "parameters": {
                    "type": "object",
                    "properties": dict(CALENDAR_PROPOSE.parameters["properties"]),
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "reply_in_group",
                "description": (
                    "Stay in the original conversation for greetings or thanks, ambiguous requests, "
                    "and unsupported actions like writing a year-end report. Use missing_quote for "
                    "'帮我总结一下' if no quote or group history context was specified."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"reason": {"type": "string", "enum": list(GROUP_REPLY_REASONS)}},
                    "required": ["reason"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "handoff_to_private",
                "description": (
                    "Transfer the request to private 1-on-1 chat with the requester. "
                    + (
                        "When the user wants to turn the quoted message into a todo or a new meeting, "
                        "use scope='current_group' and reason='quote_todo' or 'quote_meeting'. "
                        "For example, a reply saying ‘给我创建个待办，今天晚上8点’ uses quote_todo even when the "
                        "request supplies only a deadline. Use the whole-group meeting tool for explicit whole-group invites."
                        if has_quote else ""
                    )
                    + "For drafting a todo directly from a group request, use reason='group_todo' and "
                    "scope='current_group', whether it is for named colleagues, the requester, or everyone in the "
                    "current group. If the task is based on a quoted message, use quote_todo instead. "
                    "Use reason='personal_data' and scope='personal' for other personal calendar, todo, "
                    "document or meeting requests. Use 'cross_group' and 'personal' for queries about another "
                    "chat. Use reason='user_requested_dm' only when the user explicitly asks for a private "
                    "reply. For that reason, choose scope='current_group' if the topic is strictly in this group."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["personal", "current_group"],
                            "description": "'current_group' keeps THIS group bound in DM; 'personal' routes to personal DM assistant.",
                        },
                        "reason": {"type": "string", "enum": [
                            *GROUP_HANDOFF_REASONS, *(QUOTE_WRITE_ACTIONS if has_quote else ()),
                        ]},
                    },
                    "required": ["scope", "reason"],
                    "additionalProperties": False,
                },
            },
        },
    ])
    tools.append(ASK_USER_QUESTION.function_schema())
    if private:
        tools = [tool for tool in tools if tool["function"]["name"] != "handoff_to_private"]
    return tools


def disclose_tools(
    ctx: RequestContext,
    caps,
    state: AgentState | None = None,
    *,
    session=None,
    calendar_context_dates=None,
    conditional_calendar: bool = False,
) -> list[ModelTool] | list[dict]:
    """Single entry point to disclose tools from `(RequestContext, ToolCapabilities, AgentState)`."""
    if ctx.is_group:
        has_quote = bool(ctx.quoted_message or ctx.quoted_message_id)
        return disclose_group_chat_tools(has_quote=has_quote, private=False)
    if state is not None and state.observations:
        last_payload = state.observations[-1].payload
        if isinstance(last_payload, tuple) and len(last_payload) == 2 and last_payload[0] == GROUP_SEARCH.tool_id:
            return disclose_group_followup_tools(group_messages_enabled=bool(caps.group_messages_enabled))
    return disclose_private_tools(
        **caps.to_planner_kwargs(),
        conditional_calendar=conditional_calendar,
        calendar_context_dates=calendar_context_dates,
        session=session,
    )
