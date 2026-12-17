"""Provider-independent decisions and observations for bounded read execution."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Generic, Literal, TypeVar

Payload = TypeVar("Payload")
Action = TypeVar("Action")


@dataclass(frozen=True)
class AgentDecision(Generic[Action]):
    source: Literal["direct", "workflow", "model"]
    tool_id: str
    action: Action = field(repr=False)


@dataclass(frozen=True)
class GoalConstraints(Generic[Action]):
    """A server-bound read goal. The action includes all scope and query fields."""
    tool_id: str
    bound_action: Action = field(repr=False)

    def permits(self, decision: AgentDecision[Action]) -> bool:
        return decision.tool_id == self.tool_id and decision.action == self.bound_action


@dataclass(frozen=True)
class Observation(Generic[Payload]):
    status: str
    complete: bool
    payload: Payload = field(repr=False)


@dataclass(frozen=True)
class DecisionContext:
    """Bounded data selected by the calling handler for model use."""

    request: str = field(repr=False)
    observations: Mapping[str, str] = field(repr=False, default_factory=dict)


@dataclass(frozen=True)
class AgentState(Generic[Payload]):
    goal: str = field(repr=False)
    remaining_steps: int
    observations: tuple[Observation[Payload], ...] = ()
    stop_reason: str | None = None
    constraints: GoalConstraints | None = field(default=None, repr=False)


def run_read_loop(
    state: AgentState[Payload],
    initial: AgentDecision[Action],
    handlers: Mapping[str, Callable[[AgentDecision[Action], AgentState[Payload]], Observation[Payload]]],
    decide: Callable[[AgentState[Payload]], AgentDecision[Action] | None],
) -> AgentState[Payload]:
    """Run registered reads under a step budget. Handlers own authorization and replay."""
    decision = initial
    executed: list[AgentDecision[Action]] = []
    while state.remaining_steps > 0:
        if state.constraints is not None and not state.constraints.permits(decision):
            return replace(state, stop_reason="goal_mismatch")
        handler = handlers.get(decision.tool_id)
        if handler is None:
            return replace(state, stop_reason="unregistered_tool")
        if any(previous.tool_id == decision.tool_id and previous.action == decision.action for previous in executed):
            return replace(state, stop_reason="repeated_action")
        observation = handler(decision, state)
        executed.append(decision)
        state = replace(
            state, remaining_steps=state.remaining_steps - 1,
            observations=(*state.observations, observation),
        )
        if observation.status not in {"ok", "no_match", "partial"}:
            return replace(state, stop_reason=observation.status)
        if state.constraints is not None and state.remaining_steps == 0:
            # Report the outcome of a locked single read separately from budget exhaustion.
            reason = "goal_satisfied" if observation.status == "ok" and observation.complete else observation.status
            return replace(state, stop_reason=reason)
        if state.remaining_steps == 0:
            break
        next_decision = decide(state)
        if next_decision is None:
            return replace(state, stop_reason="no_next_action")
        decision = next_decision
    return replace(state, stop_reason="step_budget")
