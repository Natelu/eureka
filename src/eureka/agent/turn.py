"""Private runtime assembly. Scope candidates before binding model-visible variants."""
from dataclasses import dataclass

from eureka.agent.goal_policy import next_objective, prerequisite
from eureka.agent.skills import turn_guidance
from eureka.agent.tool_availability import disclose_loop_followup_tools, domain_guidance
from eureka.tools.domain_tools import OBJECTIVES, admitted_domains, plan_task_tool
from eureka.tools.proposals import ModelTool
from eureka.tools.registry import ToolSpec, admitted_tools, tool_spec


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

    def allows(self, spec: ToolSpec):
        if spec.category == "clarify":
            return True
        if self.complete:
            return False
        if self.kind is None:
            return spec.category in ("read", "status")
        if self.requires:
            return spec.category == "read" and any(g in self.requires for g in spec.goals)
        if spec.category == "read":
            return self.kind in spec.goals
        return self.kind in spec.goals and self.action in spec.actions


@dataclass(frozen=True)
class Turn:
    tools: tuple[ModelTool, ...]
    guidance: str


def assemble_turn(caps, facts, *, group_count=0, doc_count=0, history_groups=False,
                  source_group=False, folder_searched=False, memory=None, conversation=None,
                  switching=False, initial=False):
    constraints = GoalConstraints.from_facts(facts)
    # A direct lookup has no cross-domain plan. Keep follow-up evidence in its source.
    domains = admitted_domains(caps)
    if not initial and constraints.kind is None and facts.get("goal_evidence"):
        kinds = set(facts["goal_evidence"].values())
        domains = tuple(d for d in domains if kinds.intersection(OBJECTIVES[d]))
    candidates = disclose_loop_followup_tools(
        caps, verified_group_count=group_count, verified_doc_count=doc_count,
        has_history_groups=history_groups, source_group_bound=source_group,
        unlocked_domains=domains,
    )
    tools, goals, visible, writes = [], set(), set(), set()
    for tool in candidates:
        spec = tool_spec(tool)
        if folder_searched and spec.domain == "docs":
            continue
        goals.update(spec.goals)
        if not constraints.allows(spec):
            continue
        if spec.category == "status" and not initial:
            continue
        tools.append(tool)
        visible.add(spec.domain)
        if spec.category == "propose":
            writes.add(spec.domain)
    # A group detail contract requires a verified group. Allow planning its lookup
    # before that evidence exists, without disclosing the detail tool itself.
    if caps.group_messages_enabled and caps.group_search_enabled:
        goals.add("group_detail")
    planning = initial and bool(goals) and not facts.get("goal_plan")
    # Before the first action the server cannot infer how many domains the user
    # requested. A single observed read must never define a multi-domain goal.
    require_plan = planning and len(set(domains) - {"write_progress"}) > 1
    if require_plan:
        tools = [t for t in tools if tool_spec(t).category in {"clarify", "status"}]
        visible = {tool_spec(t).domain for t in tools}
    if planning:
        tools.append(plan_task_tool(goals))
    if memory is not None:
        tools = memory.bind(tools)
    if conversation is not None:
        tools = conversation.bind(tools, memory=memory, switching=switching)
    admitted_tools(*tools)
    guidance = turn_guidance(visible, planning=planning, require_plan=require_plan)
    hints = domain_guidance(writes | (visible & {"contacts", "messages", "docs"}), caps)
    return Turn(tuple(tools), " ".join(filter(None, (guidance, hints))))
