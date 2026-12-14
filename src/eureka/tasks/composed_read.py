"""Opt-in read composition over explicitly admitted Handler contracts."""
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import json
import logging

from eureka.agent.budget import MAX_COMPOSED_READ_STEPS
from eureka.agent.planner import PlanningFailed
from eureka.agent.runtime import AgentDecision, AgentState, DecisionContext, Observation, run_read_loop
from eureka.agent.telemetry import log_fields
from eureka.tasks.agent_model_steps import take_followup
from eureka.tools.proposals import ModelTool, ToolProposal


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReadHandler:
    tool: ModelTool
    observe: Callable[[AgentDecision[ToolProposal], AgentState], Observation]
    context: Callable[[object], dict[str, str]]
    available: Callable[[AgentState], bool]


def build_read_context(state: AgentState, handlers: dict[str, ReadHandler]) -> DecisionContext:
    """Project observations through their owning Handler before model dispatch."""
    facts = {}
    for step, observation in enumerate(state.observations, 1):
        tool_id, outcome = observation.payload
        facts.update({f"{step}.{key}": value for key, value in handlers[tool_id].context(outcome).items()})
    return DecisionContext(state.goal, facts)


def execute_composed_read(conn, lease, execution, cipher, planner, initial, handlers, *, workspace):
    def decide(state):
        contracts = tuple(handler.tool for handler in handlers.values() if handler.available(state))
        if not contracts:
            return None
        context = build_read_context(state, handlers)
        evidence_key = sha256(json.dumps(context.observations, sort_keys=True).encode()).hexdigest()
        checkpoint = take_followup(
            conn, lease, execution.principal, cipher, execution.credential_ref,
            document_workspace=workspace, observation_key=evidence_key,
            step_no=len(state.observations) + 1, step_limit=MAX_COMPOSED_READ_STEPS,
        )
        if checkpoint is None:
            return None
        try:
            proposal = planner.select_read_tool(context, contracts, checkpoint=checkpoint)
        except PlanningFailed:
            return None
        if proposal is None:
            return None
        logger.info("composed_read_decision", extra=log_fields(
            "composed_read_decision", tool_id=proposal.tool_id, step_id=len(state.observations) + 1,
            decision_source="model",
        ))
        return AgentDecision("model", proposal.tool_id, proposal)

    state = run_read_loop(
        AgentState(execution.question, MAX_COMPOSED_READ_STEPS),
        AgentDecision("model", initial.tool_id, initial),
        {tool_id: handler.observe for tool_id, handler in handlers.items()}, decide,
    )
    logger.info("composed_read_finished", extra=log_fields(
        "composed_read_finished", stop_reason=state.stop_reason,
        step_count=len(state.observations), remaining_steps=state.remaining_steps,
    ))
    return state
