"""Private runtime assembly. Scope candidates before binding model-visible variants."""
from dataclasses import dataclass, replace

from eureka.agent.capabilities import capability_guidance
from eureka.agent.goal_policy import next_objective, pending_outcomes, prerequisite
from eureka.agent.skills import turn_guidance
from eureka.agent.tool_availability import disclose_loop_followup_tools, domain_guidance
from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.doc_tools import DOC_SEARCH
from eureka.tools.ask_user_question import ASK, ask_user_question
from eureka.tools.domain_tools import admitted_domains, plan_task_tool, tool_search
from eureka.tools.group_tools import MESSAGE_SEARCH
from eureka.tools.todo_tools import TODO_LIST
from eureka.tools.proposals import ModelTool
from eureka.tools.profile_tools import CONTACT_DETAIL
from eureka.tools.registry import ToolSpec, admitted_tools, tool_spec


_DIRECT_TOOLS = frozenset({
    CALENDAR_RANGE.name,
    TODO_LIST.name,
    MESSAGE_SEARCH.name,
    "propose_my_calendar_event",
    "manage_my_calendar_events",
    "propose_my_todo",
    "manage_my_todos",
})


@dataclass(frozen=True)
class GoalConstraints:
    kind: str | None
    action: str | None
    requires: tuple[str, ...]
    complete: bool

    @classmethod
    def from_facts(cls, facts):
        current = next_objective(facts)
        if not current:
            return cls(None, None, (), bool(facts.get("goal_plan")))
        key, goal = current
        verified = facts.get("prerequisite_evidence", {}).get(key, ())
        missing = tuple(k for k in goal.get("requires", ())
                        if k not in verified and k != goal["kind"] and prerequisite(k, goal))
        return cls(goal["kind"], goal["action"], missing, False)


@dataclass(frozen=True)
class Turn:
    tools: tuple[ModelTool, ...]
    guidance: str


@dataclass(frozen=True)
class Handler:
    """One admitted, request-scoped variant. Visibility never grants execution rights."""
    tool: ModelTool
    spec: ToolSpec

    def available(self, constraints, *, initial, folder_searched, pending):
        spec = self.spec
        if spec.category == "clarify":
            return True
        if constraints.complete or (folder_searched and spec.domain == "docs"):
            return False
        if spec.category == "status":
            return initial and pending is None
        if constraints.kind is None:
            # A previous lookup is evidence, never a domain allowlist.
            if spec.category == "read" or not pending:
                return True
            # Do not offer a write until preceding declared reads have complete evidence.
            return pending[0] in spec.goals
        if constraints.requires:
            return spec.category == "read" and any(g in constraints.requires for g in spec.goals)
        if spec.category == "read":
            return constraints.kind in spec.goals
        return constraints.kind in spec.goals and constraints.action in spec.actions


def _direct_read(tool, kinds):
    # Bind after entity resolution. Never pass disclosure metadata to the provider.
    params = tool.function_schema()["function"]["parameters"]
    # Older checkpoints omitted this field. Replay them through the full review.
    params["required"] = [*params.get("required", ()), "remaining"]
    params["properties"]["remaining"] = {
        "type": "array", "maxItems": 7, "items": {"type": "string", "enum": sorted(kinds)},
        "description": "Other requested results still owed after this read. [] only for a standalone lookup.",
    }

    calendar_view = tool.name == CALENDAR_RANGE.name
    if calendar_view:
        params["properties"]["presentation"] = {
            "type": "string", "enum": ["list", "calendar_overview"],
            "description": "Choose calendar_overview for a question about how busy/scheduled the time is; list for a simple listing.",
        }

    def parse(args):
        if not isinstance(args, dict):
            return tool.parse_arguments(args)
        args = dict(args)
        presentation = args.pop("presentation", None) if calendar_view else None
        if presentation not in (None, "list", "calendar_overview"):
            raise ValueError("invalid calendar presentation")
        if "remaining" not in args:
            return replace(tool.parse_arguments(args), presentation=presentation)
        rest = args.pop("remaining")
        if not isinstance(rest, list) or len(rest) > 7 or any(
            not isinstance(k, str) or k not in kinds for k in rest
        ):
            raise ValueError("invalid remaining outcomes")
        return replace(tool.parse_arguments(args), remaining_outcomes=tuple(rest), presentation=presentation)

    return replace(tool, parameters=params, parse_arguments=parse)


def contact_detail_refs(memory=None, conversation=None):
    """Only a unique delivered person or explicitly verified/selected loop candidate."""
    refs = set()
    if memory is not None:
        refs.update(k for k in (*memory.selected_people, *memory.facts.get("resolved_contact_refs", ()))
                    if k in memory.contacts)
    if conversation is not None:
        candidates = conversation.references()
        counts = {}
        for ref in candidates.values():
            if ref.kind == "C":
                counts[ref.task] = counts.get(ref.task, 0) + 1
        refs.update(k for k, ref in candidates.items()
                    if ref.kind == "C" and counts.get(ref.task) == 1)
    return frozenset(refs)


def _bind_contact_details(tool, refs):
    params = tool.function_schema()["function"]["parameters"]
    params["properties"]["context_ref"]["enum"] = sorted(refs)

    def parse(args):
        proposal = tool.parse_arguments(args)
        if proposal.context_ref not in refs:
            raise ValueError("contact detail requires one verified person reference")
        return proposal

    return replace(tool, parameters=params, parse_arguments=parse)


def assemble_turn(caps, facts, *, group_count=0, doc_count=0, history_groups=False,
                  source_group=False, folder_searched=False, memory=None, conversation=None,
                  switching=False, initial=False):
    constraints = GoalConstraints.from_facts(facts)
    candidates = disclose_loop_followup_tools(
        caps, verified_group_count=group_count, verified_doc_count=doc_count,
        has_history_groups=history_groups, source_group_bound=source_group,
        unlocked_domains=admitted_domains(caps), split_calendar_batch=True, contact_detail_enabled=True,
    )
    discovered = facts.get("discovered_tools", ())
    pending = pending_outcomes(facts) if facts.get("objectives") else None
    tools, goals, visible, writes, deferred = [], set(), set(), set(), set()
    detail_refs = contact_detail_refs(memory, conversation)
    handlers = (Handler(tool, tool_spec(tool)) for tool in candidates)
    for handler in handlers:
        if not handler.available(constraints, initial=initial, folder_searched=folder_searched,
                                 pending=pending):
            continue
        tool, spec = handler.tool, handler.spec
        goals.update(spec.goals)
        if tool.tool_id == ASK:
            # No observed candidates yet. Validated dates/times/duration are real
            # preferences; free-form model guesses are not selectable entities.
            tool = ask_user_question(candidates={}, allow_preference_options=True)
        if tool.tool_id == CONTACT_DETAIL.tool_id:
            # Do not advertise a callable detail tool until identity is uniquely resolved.
            if detail_refs:
                tools.append(_bind_contact_details(tool, detail_refs))
                visible.add(spec.domain)
            continue
        # A plan already selects an admitted goal and its prerequisites.
        direct_refinement = (
            initial and tool.tool_id == DOC_SEARCH.tool_id and conversation is not None
            and getattr(conversation, "latest_document_query", None) is not None
        )
        # A delivered document focus adds a bound search schema and needs its
        # previous query in the model context. Defer unrelated write schemas
        # until the model discovers them or selects a declared goal. The same
        # scoped catalog is rebuilt during tool-search execution and replay.
        document_focused = (initial and conversation is not None
                            and getattr(conversation, "latest_document_query", None) is not None)
        defer_write = document_focused and spec.category == "propose"
        if (constraints.kind is None and spec.category != "clarify"
                and (tool.name not in _DIRECT_TOOLS or defer_write)
                and tool.name not in discovered and not direct_refinement):
            deferred.add(tool.name)
            continue
        tools.append(tool)
        visible.add(spec.domain)
        if spec.category == "propose":
            writes.add(spec.domain)
    if caps.group_messages_enabled and caps.group_search_enabled:
        goals.add("group_detail")
    if memory is not None:
        tools = memory.bind(tools)
    if conversation is not None:
        tools = conversation.bind(tools, memory=memory, switching=switching)
    planning = bool(goals) and not facts.get("objectives") and not discovered
    # Local discovery does not consume the first business read's coverage declaration.
    if initial and not facts.get("objectives") and not facts.get("goal_evidence"):
        tools = [_direct_read(t, goals) if tool_spec(t).category == "read" else t for t in tools]
    if planning:
        tools.append(plan_task_tool(goals))
    if deferred:
        tools.append(tool_search(deferred))
    admitted_tools(*tools)
    guidance = turn_guidance(visible, planning=planning, discovery=bool(deferred))
    hints = domain_guidance(writes | (visible & {"contacts", "messages", "docs"}), caps)
    return Turn(tuple(tools), " ".join(filter(None, (guidance, hints, capability_guidance(caps, tools)))))
