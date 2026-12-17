"""One bounded, scope-locked read for explicit group history and literal search."""
from dataclasses import dataclass, field, replace
from datetime import timedelta
import logging

from eureka.agent.planner import CALENDAR_ZONE, PlanningFailed
from eureka.agent.runtime import AgentDecision, AgentState, GoalConstraints, Observation, run_read_loop
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_messages import DEFAULT_SEARCH_DAYS
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tools.group_tools import GROUP_MESSAGES, MESSAGE_SEARCH
from eureka.tools.proposals import ToolProposal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GroupReadAction:
    proposal: ToolProposal = field(repr=False)
    group_ref: str | None = field(repr=False)


def run_group_read(execution, tool, proposal, observe, *, group_ref=None, fixed_arguments=None):
    """Keep durable arguments unchanged. Rebuild the effective window from Inbox time on replay."""
    if tool is not GROUP_MESSAGES and tool is not MESSAGE_SEARCH:
        raise PlanningFailed("unsupported group read")
    if proposal.tool_id != tool.tool_id or not proposal.group_query:
        raise PlanningFailed("missing group scope")
    if tool is MESSAGE_SEARCH and not proposal.message_keyword:
        raise PlanningFailed("missing search keyword")

    def bind(selected):
        if tool is MESSAGE_SEARCH and selected.start_date is None and selected.end_date is None:
            day = execution.received_at.astimezone(CALENDAR_ZONE).date()
            selected = replace(selected, start_date=day - timedelta(days=DEFAULT_SEARCH_DAYS - 1), end_date=day)
        if selected.start_date is None or selected.end_date is None:
            raise PlanningFailed("missing group read window")
        return GroupReadAction(selected, group_ref)

    constraints = GoalConstraints(tool.tool_id, bind(proposal))
    source = "model"
    if fixed_arguments is not None:
        proposal = checkpoint_fixed_tool(execution.checkpoint, tool, fixed_arguments)
        source = "direct"

    def handle(decision, _state):
        action = decision.action
        result = observe(action.proposal, action.group_ref)
        return Observation(result.status, result.status in {"ok", "no_match"}, result)

    state = run_read_loop(
        AgentState(execution.question, 1, constraints=constraints),
        AgentDecision(source, proposal.tool_id, bind(proposal)),
        {tool.tool_id: handle}, lambda _: None,
    )
    logger.info("agent_read_loop_finished", extra=log_fields(
        "agent_read_loop_finished", tool_id=tool.tool_id, decision_source=source,
        stop_reason=state.stop_reason, step_count=len(state.observations), remaining_steps=state.remaining_steps,
    ))
    if not state.observations:
        raise PlanningFailed("group read outside the original goal")
    return state.observations[0].payload
