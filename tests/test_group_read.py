from dataclasses import replace
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eureka.agent.planner import PlanningFailed
from eureka.agent.runtime import AgentDecision, AgentState, GoalConstraints, Observation, run_read_loop
from eureka.tasks.agent_message_search import execute_exact_group_search
from eureka.tasks.group_read import GroupReadAction, run_group_read
from eureka.tools.gateway_messages import MessageSearchOutcome
from eureka.tools.group_tools import MESSAGE_SEARCH


ARGS = {"group_name": "合成群", "keyword": "ExactKey"}
DAY = date(2026, 12, 17)
SPAN = (date(2026, 12, 4), DAY)


def execution():
    return SimpleNamespace(
        question="合成群关于 ExactKey 的消息",
        received_at=datetime(2026, 12, 16, 16, 1, tzinfo=timezone.utc),
        checkpoint=Mock(side_effect=lambda dispatch, parse, **kw: dispatch()),
    )


@pytest.mark.parametrize("change", ["tool", "group_query", "group_ref", "message_keyword", "message_sender",
                                    "start_date", "end_date"])
def test_locked_goal_blocks_drift_before_a_second_read(change):
    proposal = MESSAGE_SEARCH.parse_arguments(ARGS)
    original = GroupReadAction(proposal, "private-ref")
    tool_id = proposal.tool_id
    goal = GoalConstraints(tool_id, original)
    state = AgentState("private goal", 2, constraints=goal)
    assert "ExactKey" not in repr(state) and "private-ref" not in repr(goal)
    first = AgentDecision("direct", tool_id, original)
    changed = replace(first, source="model")
    if change == "tool":
        changed = replace(changed, tool_id="other")
    elif change == "group_ref":
        changed = replace(changed, action=replace(original, group_ref="other"))
    else:
        value = DAY if change.endswith("date") else "different"
        changed = replace(changed, action=replace(original, proposal=replace(proposal, **{change: value})))
    read = Mock(return_value=Observation("no_match", True, None))
    result = run_read_loop(state, first, {tool_id: read, "other": read}, lambda _: changed)
    assert result.stop_reason == "goal_mismatch" and len(result.observations) == 1
    read.assert_called_once()


def test_effective_window_uses_inbox_day_without_changing_fixed_checkpoint():
    ctx = execution()
    read = Mock(return_value=MessageSearchOutcome("no_match"))
    proposal = MESSAGE_SEARCH.parse_arguments(ARGS)
    run_group_read(ctx, MESSAGE_SEARCH, proposal, read, group_ref="approved", fixed_arguments=ARGS)
    read.assert_called_once_with(replace(proposal, start_date=SPAN[0], end_date=SPAN[1]), "approved")
    assert ctx.checkpoint.call_args.kwargs["fixed_action"] == {
        "tool_id": proposal.tool_id, "arguments": {"group_name": "合成群", "keyword": "ExactKey"},
    }


def test_changed_checkpoint_cannot_expand_scope():
    ctx = execution()
    read = Mock()
    proposal = MESSAGE_SEARCH.parse_arguments(ARGS)
    ctx.checkpoint.side_effect = lambda *a, **kw: replace(proposal, group_query="其他群")
    with pytest.raises(PlanningFailed, match="outside the original goal"):
        run_group_read(ctx, MESSAGE_SEARCH, proposal, read, fixed_arguments=ARGS)
    read.assert_not_called()


@pytest.mark.parametrize("change", [
    {"keyword": "exactkey"}, {"date_range": (DAY, DAY)}, {"group_ref": "other"}, {"sender_name": "other"},
    {"hits": (SimpleNamespace(single_chat=True),)},
])
def test_exact_search_rejects_inconsistent_observation(monkeypatch, change):
    outcome = MessageSearchOutcome("ok", "ExactKey", "合成群", group_ref="approved", date_range=SPAN)
    read = Mock(return_value=replace(outcome, **change))
    monkeypatch.setattr("eureka.tasks.agent_message_search.observe_scoped_message_search", read)
    config = SimpleNamespace(composed_read_enabled=True, composed_group_ref="approved", group_summary_model_enabled=True)
    result = execute_exact_group_search(
        None, None, execution(), MESSAGE_SEARCH.parse_arguments(ARGS), ARGS, oauth=None,
        dws_mcp=config, question_cipher=None, planner=None, stream=Mock(),
    )
    assert result.status == "unavailable" and not result.hits
    read.assert_called_once()
