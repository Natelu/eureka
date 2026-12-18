"""Static registry of model-facing contracts and initial tool admission."""

from dataclasses import dataclass

from eureka.tools.ask_user_question import ASK_USER_QUESTION
from eureka.tools.context_tools import READ_PROGRESS, MESSAGE_TODO
from eureka.tools.domain_tools import ENABLE_TOOLS_CANONICAL, OBJECTIVES, plan_task_tool
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH
from eureka.tools.group_tools import CHAT_INBOX, MY_MENTIONS, UNREAD_CHATS, GROUP_DETAIL
from eureka.tools.todo_tools import TODO_MANAGE, TODO_ASSIGNED, TODO_BATCH, todo_creation_tools
from eureka.tools.calendar_tools import (
    CALENDAR_MANAGE, CALENDAR_PROPOSE_WITH_BATCH, CALENDAR_MEETING_PROPOSE_WITH_BATCH,
    CALENDAR_BATCH_CREATE, CALENDAR_CANCEL, CALENDAR_FUNCTION, CALENDAR_MEETING_PROPOSE,
    CALENDAR_PROPOSE, CALENDAR_RANGE, CALENDAR_UPDATE,
)
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH, REPORT_EXCERPT_CONFLICT
from eureka.tools.gateway_calendar import CALENDAR_TODAY_TOOL
from eureka.tools.group_tools import GROUP_MESSAGE_LABELS, GROUP_MESSAGES, GROUP_SEARCH, MESSAGE_SEARCH
from eureka.tools.profile_tools import CONTACT_SEARCH, SELF_PROFILE
from eureka.tools.proposals import ModelTool
from eureka.tools.todo_tools import TODO_LIST, TODO_PROPOSE


# Canonical contracts for callers that refer to a tool by semantic ID.
# The appointment-only schema is a narrower variant of the meeting schema.
_BY_ID = {
    tool.tool_id: tool
    for tool in (
        plan_task_tool(k for kinds in OBJECTIVES.values() for k in kinds),
        ENABLE_TOOLS_CANONICAL, READ_PROGRESS, MESSAGE_TODO, ASK_USER_QUESTION, DOC_READ, DOC_SEARCH, CHAT_INBOX, MY_MENTIONS, UNREAD_CHATS, GROUP_DETAIL, TODO_MANAGE, CALENDAR_MANAGE,
        SELF_PROFILE, CONTACT_SEARCH, GROUP_SEARCH, GROUP_MESSAGES, MESSAGE_SEARCH, GROUP_MESSAGE_LABELS,
        CALENDAR_RANGE, CALENDAR_MEETING_PROPOSE, CALENDAR_BATCH_CREATE, CALENDAR_UPDATE, CALENDAR_CANCEL,
        TODO_LIST, TODO_PROPOSE, DOCUMENT_SEARCH, DOCUMENT_CONTENT, REPORT_EXCERPT_CONFLICT,
    )
}
_LEGACY_TODAY = ModelTool(CALENDAR_FUNCTION, CALENDAR_TODAY_TOOL, "Legacy calendar-today selection", {})


def admitted_tools(*tools: ModelTool) -> dict[str, ModelTool]:
    """Build the function-name allowlist for the contracts selected by runtime policy."""
    result = {tool.name: tool for tool in tools}
    if len(result) != len(tools):
        raise ValueError("duplicate admitted tool name")
    return result


def resolve_admitted_tool(name: str, admitted: ModelTool | str) -> ModelTool:
    if not isinstance(admitted, str):
        # Each variant has its own parser and admission policy but uses the same confirmation gateway.
        canonical = _BY_ID.get(admitted.tool_id)
        if admitted.tool_id == TODO_PROPOSE.tool_id:
            canonical = {t.name: t for t in (TODO_PROPOSE, TODO_ASSIGNED, TODO_BATCH)}.get(name)
        if canonical is None or name != admitted.name or name != canonical.name:
            raise ValueError("unregistered tool contract")
        return admitted
    if (name, admitted) == (CALENDAR_FUNCTION, CALENDAR_TODAY_TOOL):
        return _LEGACY_TODAY
    tool = _BY_ID.get(admitted)
    if tool is None or name != tool.name:
        raise ValueError("unregistered tool name or alias")
    return tool


def initial_tools(*, lookup_kind=None, scoped_summary=False, conditional_calendar=False, calendar_enabled=False,
                  calendar_write_enabled=False, todo_read_enabled=False, todo_write_enabled=False,
                  contact_search_enabled=False, meeting_invite_enabled=False, group_search_enabled=False,
                  group_messages_enabled=False, form_card_enabled=False, doc_search_enabled=False,
                  todo_manage_enabled=False):
    """Select Step-0 enabled schema variants for a private request (capability-driven, no regex narrowing)."""
    del lookup_kind, scoped_summary  # Deprecated regex pre-filters removed in P3.
    if conditional_calendar:
        return [CALENDAR_RANGE] if calendar_enabled else []

    tools = []
    if contact_search_enabled:
        tools.append(CONTACT_SEARCH)
    if group_search_enabled:
        tools.append(GROUP_SEARCH)
    if group_messages_enabled:
        # Cohesive Step-0 chat surface: keyword search + unified inbox (@me / unread).
        # Raw/summarized C07 history is progressively disclosed after a group is verified.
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
        tools.extend(todo_creation_tools(contact_search_enabled, form_card_enabled))
        if todo_manage_enabled:
            tools.append(TODO_MANAGE)
    return tools or [SELF_PROFILE]

@dataclass(frozen=True)
class ToolSpec:
    domain: str
    category: str
    goals: tuple[str, ...]
    actions: tuple[str, ...] = ()


# Variants retain their actual parser. Metadata never widens a bound contract.
_TOOL_SPECS = {
    CALENDAR_RANGE.tool_id: ToolSpec("calendar", "read", ("calendar", "calendar_today")),
    TODO_LIST.tool_id: ToolSpec("todo", "read", ("todos", "todos_all", "todos_done", "todos_undone")),
    CONTACT_SEARCH.tool_id: ToolSpec("contacts", "read", ("contacts",)),
    GROUP_SEARCH.tool_id: ToolSpec("messages", "read", ("groups",)),
    GROUP_MESSAGES.tool_id: ToolSpec("messages", "read", ("messages",)),
    GROUP_DETAIL.tool_id: ToolSpec("messages", "read", ("group_detail",)),
    MESSAGE_SEARCH.tool_id: ToolSpec("messages", "read", ("messages",)),
    CHAT_INBOX.tool_id: ToolSpec("messages", "read", ("unread", "mentions")),
    DOC_SEARCH.tool_id: ToolSpec("docs", "read", ("document_search",)),
    DOC_READ.tool_id: ToolSpec("docs", "read", ("document",)),
    CALENDAR_PROPOSE.tool_id: ToolSpec("calendar", "propose", ("calendar_write",), ("create",)),
    CALENDAR_MANAGE.tool_id: ToolSpec("calendar", "propose", ("calendar_write",), ("update", "delete")),
    TODO_PROPOSE.tool_id: ToolSpec("todo", "propose", ("todo_write",), ("create",)),
    MESSAGE_TODO.tool_id: ToolSpec("todo", "propose", ("todo_write",), ("create",)),
    TODO_MANAGE.tool_id: ToolSpec("todo", "propose", ("todo_write",), ("update", "delete", "complete", "reopen")),
    READ_PROGRESS.tool_id: ToolSpec("write_progress", "status", ()),
    ASK_USER_QUESTION.tool_id: ToolSpec("", "clarify", ()),
}


def tool_spec(tool):
    resolve_admitted_tool(tool.name, tool)
    return _TOOL_SPECS[tool.tool_id]
