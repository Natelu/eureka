"""Static registry of model-facing contracts and initial tool admission."""

from eureka.tools.calendar_tools import (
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
        canonical = _BY_ID.get(admitted.tool_id)
        if canonical is None or name != admitted.name or name != canonical.name:
            raise ValueError("unregistered tool contract")
        return admitted
    if (name, admitted) == (CALENDAR_FUNCTION, CALENDAR_TODAY_TOOL):
        return _LEGACY_TODAY
    tool = _BY_ID.get(admitted)
    if tool is None or name != tool.name:
        raise ValueError("unregistered tool name or alias")
    return tool


def initial_tools(*, lookup_kind, scoped_summary, conditional_calendar, calendar_enabled, calendar_write_enabled,
                  todo_read_enabled, todo_write_enabled, contact_search_enabled, meeting_invite_enabled,
                  group_search_enabled, group_messages_enabled, form_card_enabled, document_search_enabled):
    """Select the enabled schema variants for an admitted private request."""
    if conditional_calendar:
        return [CALENDAR_RANGE] if calendar_enabled else []
    if scoped_summary:
        return [MESSAGE_SEARCH] if group_messages_enabled else []
    if lookup_kind == "group":
        return [GROUP_SEARCH] if group_search_enabled else []
    if lookup_kind == "person":
        return [CONTACT_SEARCH] if contact_search_enabled else []

    tools = [SELF_PROFILE]
    for enabled, tool in (
        (document_search_enabled, DOCUMENT_SEARCH),
        (contact_search_enabled, CONTACT_SEARCH),
        (group_search_enabled, GROUP_SEARCH),
        (group_messages_enabled, MESSAGE_SEARCH),
        (calendar_enabled, CALENDAR_RANGE),
    ):
        if enabled:
            tools.append(tool)
    if calendar_write_enabled:
        tools.append(CALENDAR_MEETING_PROPOSE if meeting_invite_enabled else CALENDAR_PROPOSE)
        if form_card_enabled:
            tools.append(CALENDAR_BATCH_CREATE)
        tools.extend((CALENDAR_UPDATE, CALENDAR_CANCEL))
    if todo_read_enabled:
        tools.append(TODO_LIST)
    if todo_write_enabled:
        tools.append(TODO_PROPOSE)
    return tools
