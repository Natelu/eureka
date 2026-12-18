"""Static registry of model-facing contracts and initial tool admission."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from eureka.tools.calendar_tools import (
    EDIT_DRAFT, CALENDAR_BATCH_CREATE, CALENDAR_CANCEL, CALENDAR_FUNCTION, CALENDAR_MEETING_PROPOSE,
    CALENDAR_PROPOSE, CALENDAR_RANGE, CALENDAR_UPDATE,
)
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH, REPORT_EXCERPT_CONFLICT
from eureka.tools.gateway_calendar import CALENDAR_TODAY_TOOL
from eureka.tools.group_tools import (
    COMPOSED_SEARCH, GROUP_MESSAGE_LABELS, GROUP_MESSAGES, GROUP_SEARCH, MESSAGE_SEARCH,
    REFERENCE_SEARCH, SCOPED_SEARCH, group_label_contract,
)
from eureka.tools.office_queries import CALENDAR_DETAIL, MESSAGE_CONTEXT
from eureka.tools.profile_tools import CONTACT_SEARCH, CONTACT_VERIFY_FROM_EVIDENCE, SELF_PROFILE
from eureka.tools.proposals import ModelTool
from eureka.tools.video_meetings import VIDEO_JOIN, VIDEO_LIST
from eureka.tools.todo_tools import FILTERED_TODOS, TODO_LIST, TODO_PROPOSE


@dataclass(frozen=True)
class ToolSpec:
    contract: ModelTool
    phases: tuple[str, ...]
    kind: Literal["read", "propose", "analysis"] = "read"
    variant: str = "default"
    version: int = 1

    @property
    def scene(self) -> str:
        return _SCENES[self.contract.tool_id]


# Organize by employee task. A history read belongs with messages, not group discovery.
_SCENES = {
    tool.tool_id: scene
    for scene, tools in {
        "people": (SELF_PROFILE, CONTACT_SEARCH),
        "groups": (GROUP_SEARCH,),
        "messages": (GROUP_MESSAGES, MESSAGE_SEARCH, MESSAGE_CONTEXT),
        "documents": (DOCUMENT_SEARCH, DOCUMENT_CONTENT),
        "calendar": (EDIT_DRAFT, CALENDAR_RANGE, CALENDAR_DETAIL, CALENDAR_MEETING_PROPOSE, CALENDAR_BATCH_CREATE,
                     CALENDAR_UPDATE, CALENDAR_CANCEL),
        "video_meetings": (VIDEO_LIST, VIDEO_JOIN),
        "todos": (TODO_LIST, TODO_PROPOSE),
        "evidence": (GROUP_MESSAGE_LABELS, REPORT_EXCERPT_CONFLICT),
    }.items()
    for tool in tools
}


# Phases restrict the contracts a caller may supply. The caller must still establish
# user admission, provider availability and evidence before supplying candidates.
_SPECS = (
    ToolSpec(EDIT_DRAFT, ("initial",), "propose"),
    ToolSpec(SELF_PROFILE, ("initial",)),
    ToolSpec(CONTACT_SEARCH, ("initial", "read_decision")),
    ToolSpec(CONTACT_VERIFY_FROM_EVIDENCE, ("read_decision",), variant="verified"),
    ToolSpec(GROUP_SEARCH, ("initial",)),
    ToolSpec(MESSAGE_CONTEXT, ("fixed",)),
    ToolSpec(VIDEO_LIST, ("fixed", "contextual")),
    ToolSpec(VIDEO_JOIN, ("fixed",)),
    ToolSpec(CALENDAR_DETAIL, ("fixed",)),
    ToolSpec(GROUP_MESSAGES, ("fixed",)),
    ToolSpec(MESSAGE_SEARCH, ("initial", "fixed")),
    ToolSpec(SCOPED_SEARCH, ("message_followup",), variant="keyword"),
    ToolSpec(REFERENCE_SEARCH, ("message_followup",), variant="reference"),
    ToolSpec(COMPOSED_SEARCH, ("read_decision",), variant="composed"),
    ToolSpec(CALENDAR_RANGE, ("initial", "fixed")),
    ToolSpec(CALENDAR_MEETING_PROPOSE, ("initial",), "propose"),
    ToolSpec(CALENDAR_PROPOSE, ("initial",), "propose", "solo"),
    ToolSpec(CALENDAR_BATCH_CREATE, ("initial",), "propose"),
    ToolSpec(CALENDAR_UPDATE, ("initial",), "propose"),
    ToolSpec(CALENDAR_CANCEL, ("initial",), "propose"),
    ToolSpec(FILTERED_TODOS, ("fixed", "contextual"), variant="filtered"),
    ToolSpec(TODO_LIST, ("initial", "todo_followup", "fixed")),
    ToolSpec(TODO_PROPOSE, ("initial",), "propose"),
    ToolSpec(DOCUMENT_SEARCH, ("initial", "read_decision", "fixed")),
    ToolSpec(DOCUMENT_CONTENT, ("read_decision", "fixed")),
    ToolSpec(REPORT_EXCERPT_CONFLICT, ("evidence_comparison",), "analysis"),
    ToolSpec(GROUP_MESSAGE_LABELS, ("group_history_labels",), "analysis"),
)


def _index(specs):
    table = {}
    names = {}
    phases = {
        "read": {"contextual", "initial", "fixed", "read_decision", "message_followup", "todo_followup"},
        "analysis": {"group_history_labels", "evidence_comparison"},
        "propose": {"initial"},
    }
    for spec in specs:
        tool = spec.contract
        key = (tool.tool_id, spec.variant, spec.version)
        if key in table or names.setdefault(tool.name, tool.tool_id) != tool.tool_id:
            raise ValueError("duplicate tool registration")
        if tool.tool_id not in _SCENES or not spec.phases or not set(spec.phases) <= phases.get(spec.kind, set()):
            raise ValueError("invalid tool phase")
        table[key] = spec
    for spec in specs:
        canonical = table.get((spec.contract.tool_id, "default", spec.version))
        if canonical is None or canonical.contract.name != spec.contract.name or canonical.kind != spec.kind:
            raise ValueError("variant does not match canonical tool")
    return MappingProxyType(table)


REGISTRY = _index(_SPECS)
_BY_ID = {s.contract.tool_id: s.contract for s in REGISTRY.values() if s.variant == "default"}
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


@dataclass(frozen=True)
class ToolSnapshot:
    """Single step's advertised contracts and matching parser allowlist."""
    tools: tuple[ModelTool, ...]
    allowed: Mapping[str, ModelTool | str]
    read_only: tuple[ModelTool, ...]

    @property
    def read_ids(self) -> set[str]:
        ids = {tool.tool_id for tool in self.read_only}
        if CALENDAR_FUNCTION in self.allowed:
            ids.add(CALENDAR_TODAY_TOOL)
        return ids


def snapshot(phase: str, tools: Iterable[ModelTool], *, accept_today=False, scenes: frozenset[str] | None = None) -> ToolSnapshot:
    selected = tuple(tools)
    visible = []
    reads = []
    for tool in selected:
        # Resolve by trusted registration, never by a model-supplied ID or name alone.
        spec = next((s for s in REGISTRY.values() if s.contract is tool), None)
        if spec is None or phase not in spec.phases:
            raise ValueError("unregistered tool or invalid phase")
        if scenes is not None and spec.scene not in scenes:
            continue
        visible.append(tool)
        if spec.kind == "read":
            reads.append(tool)
    allowed = admitted_tools(*visible)
    if accept_today and CALENDAR_RANGE in visible:
        allowed[CALENDAR_FUNCTION] = CALENDAR_TODAY_TOOL
    return ToolSnapshot(tuple(visible), MappingProxyType(allowed), tuple(reads))


def initial_snapshot(*, source, meeting, draft=False, **options) -> ToolSnapshot:
    tools = initial_tools(**options)
    if meeting:
        tools = ([CALENDAR_MEETING_PROPOSE if options["meeting_invite_enabled"] else CALENDAR_PROPOSE]
                 if options["calendar_write_enabled"] else [])
    elif source:
        scenes = frozenset({source}) if source in {"documents", "messages"} else frozenset()
        return snapshot("initial", tools, scenes=scenes)
    elif (draft and options["calendar_write_enabled"] and not options["lookup_kind"]
          and not options["scoped_summary"] and not options["conditional_calendar"]
          and (draft == "time" or options["meeting_invite_enabled"])):
        tools.append(EDIT_DRAFT)
    return snapshot("initial", tools, accept_today=options["lookup_kind"] is None)


def contextual_snapshot(step):
    """Extend only capabilities already admitted for the user's own lists."""
    tools = list(step.tools)
    if CALENDAR_RANGE in tools:
        tools.append(snapshot("contextual", (VIDEO_LIST,)).tools[0])
    if TODO_LIST in tools:
        tools[tools.index(TODO_LIST)] = snapshot("contextual", (FILTERED_TODOS,)).tools[0]
    allowed = admitted_tools(*tools)
    if CALENDAR_FUNCTION in step.allowed:
        allowed[CALENDAR_FUNCTION] = CALENDAR_TODAY_TOOL
    return ToolSnapshot(tuple(tools), MappingProxyType(allowed),
                        tuple(t for t in tools if t in step.read_only or t in (VIDEO_LIST, FILTERED_TODOS)))


def label_snapshot(count: int) -> ToolSnapshot:
    """Specialize the registered label contract to the current excerpt indices."""
    base = snapshot("group_history_labels", (GROUP_MESSAGE_LABELS,))
    report = group_label_contract(count)
    if (report.name, report.tool_id) != (base.tools[0].name, base.tools[0].tool_id):
        raise ValueError("unregistered label contract")
    return ToolSnapshot((report,), MappingProxyType(admitted_tools(report)), ())
