"""Static registry of model-facing contracts and tool metadata."""

from dataclasses import dataclass

from eureka.tools.ask_user_question import ASK_USER_QUESTION
from eureka.tools.context_tools import READ_PROGRESS, MESSAGE_TODO
from eureka.tools.domain_tools import ENABLE_TOOLS_CANONICAL, OBJECTIVES, plan_task_tool, tool_search
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH
from eureka.tools.group_tools import CHAT_INBOX, MY_MENTIONS, UNREAD_CHATS, GROUP_DETAIL
from eureka.tools.todo_tools import TODO_MANAGE, TODO_ASSIGNED, TODO_BATCH
from eureka.tools.calendar_tools import (
    CALENDAR_MANAGE,
    CALENDAR_BATCH_CREATE, CALENDAR_CANCEL, CALENDAR_FUNCTION, CALENDAR_MEETING_PROPOSE,
    CALENDAR_PROPOSE, CALENDAR_RANGE, CALENDAR_UPDATE,
)
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH, REPORT_EXCERPT_CONFLICT
from eureka.tools.gateway_calendar import CALENDAR_TODAY_TOOL
from eureka.tools.group_tools import GROUP_MESSAGE_LABELS, GROUP_MESSAGES, GROUP_SEARCH, MESSAGE_SEARCH
from eureka.tools.profile_tools import CONTACT_DETAIL, CONTACT_SEARCH, SELF_PROFILE
from eureka.tools.meeting_edits import MEETING_DRAFT_EDIT
from eureka.tools.proposals import ModelTool
from eureka.tools.todo_tools import TODO_LIST, TODO_PROPOSE
from eureka.tools.video_meetings import VIDEO_JOIN, VIDEO_LIST


# Canonical contracts for callers that refer to a tool by semantic ID.
# The appointment-only schema is a narrower variant of the meeting schema.
_BY_ID = {
    tool.tool_id: tool
    for tool in (
        tool_search(()), plan_task_tool(k for kinds in OBJECTIVES.values() for k in kinds),
        ENABLE_TOOLS_CANONICAL, READ_PROGRESS, MESSAGE_TODO, ASK_USER_QUESTION, DOC_READ, DOC_SEARCH, CHAT_INBOX, MY_MENTIONS, UNREAD_CHATS, GROUP_DETAIL, TODO_MANAGE, CALENDAR_MANAGE,
        SELF_PROFILE, CONTACT_SEARCH, CONTACT_DETAIL, GROUP_SEARCH, GROUP_MESSAGES, MESSAGE_SEARCH, GROUP_MESSAGE_LABELS,
        CALENDAR_RANGE, CALENDAR_MEETING_PROPOSE, CALENDAR_BATCH_CREATE, CALENDAR_UPDATE, CALENDAR_CANCEL,
        TODO_LIST, TODO_PROPOSE, DOCUMENT_SEARCH, DOCUMENT_CONTENT, REPORT_EXCERPT_CONFLICT, MEETING_DRAFT_EDIT,
        VIDEO_LIST, VIDEO_JOIN,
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


@dataclass(frozen=True)
class ToolSpec:
    domain: str
    category: str
    goals: tuple[str, ...]
    actions: tuple[str, ...] = ()


# Variants retain their actual parser. Metadata never widens a bound contract.
_TOOL_SPECS = {
    CALENDAR_RANGE.tool_id: ToolSpec("calendar", "read", ("calendar", "calendar_today")),
    VIDEO_LIST.tool_id: ToolSpec("calendar", "read", ("calendar",)),
    VIDEO_JOIN.tool_id: ToolSpec("calendar", "read", ("calendar",)),
    TODO_LIST.tool_id: ToolSpec("todo", "read", ("todos", "todos_all", "todos_done", "todos_undone")),
    CONTACT_SEARCH.tool_id: ToolSpec("contacts", "read", ("contacts",)),
    CONTACT_DETAIL.tool_id: ToolSpec("contacts", "read", ("contact_details",)),
    GROUP_SEARCH.tool_id: ToolSpec("messages", "read", ("groups",)),
    GROUP_MESSAGES.tool_id: ToolSpec("messages", "read", ("messages",)),
    GROUP_DETAIL.tool_id: ToolSpec("messages", "read", ("group_detail",)),
    MESSAGE_SEARCH.tool_id: ToolSpec("messages", "read", ("messages",)),
    CHAT_INBOX.tool_id: ToolSpec("messages", "read", ("unread", "mentions")),
    DOC_SEARCH.tool_id: ToolSpec("docs", "read", ("document_search",)),
    DOC_READ.tool_id: ToolSpec("docs", "read", ("document",)),
    CALENDAR_PROPOSE.tool_id: ToolSpec("calendar", "propose", ("calendar_write",), ("create",)),
    CALENDAR_BATCH_CREATE.tool_id: ToolSpec("calendar", "propose", ("calendar_write",), ("create",)),
    CALENDAR_MANAGE.tool_id: ToolSpec("calendar", "propose", ("calendar_write",),
                                    ("update", "delete", "add_attendees", "remove_attendees")),
    TODO_PROPOSE.tool_id: ToolSpec("todo", "propose", ("todo_write",), ("create",)),
    MESSAGE_TODO.tool_id: ToolSpec("todo", "propose", ("todo_write",), ("create",)),
    TODO_MANAGE.tool_id: ToolSpec("todo", "propose", ("todo_write",), ("update", "delete", "complete", "reopen")),
    READ_PROGRESS.tool_id: ToolSpec("write_progress", "status", ()),
    ASK_USER_QUESTION.tool_id: ToolSpec("", "clarify", ()),
}


def tool_spec(tool):
    resolve_admitted_tool(tool.name, tool)
    return _TOOL_SPECS[tool.tool_id]
