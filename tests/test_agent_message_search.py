from datetime import date, datetime, timezone
from unittest.mock import Mock

import pytest

from eureka.agent.planner import PlanningFailed
from eureka.integrations.dingtalk.dws_messages import MessageSearchHit
from eureka.tasks import agent_message_search
from eureka.tools.gateway import MessageSearchOutcome
from eureka.tools.proposals import ToolProposal


@pytest.mark.parametrize("reason", ["no_checkpoint", "planner_stops", "planner_fails"])
def test_unresolved_decision_reference_is_partial(monkeypatch, reason):
    day = date(2026, 12, 9)
    hit = MessageSearchHit("message", "group", "评审群", False, datetime.now(timezone.utc), "员工", "见 DEC-42")
    first = MessageSearchOutcome("ok", keyword="评审", hits=(hit,), date_range=(day, day), group_ref="group")
    observe = Mock(return_value=first)
    monkeypatch.setattr(agent_message_search, "_checkpoint_search", observe)
    monkeypatch.setattr(agent_message_search, "take_followup", Mock(return_value=None if reason == "no_checkpoint" else Mock()))
    planner = Mock()
    planner.plan_message_search_followup.return_value = None
    if reason == "planner_fails":
        planner.plan_message_search_followup.side_effect = PlanningFailed
    on_followup = Mock()
    result = agent_message_search.search_with_followup(
        None, None, None, None, None, planner=planner, question="找评审结论和异议",
        proposal=ToolProposal("fixture", message_keyword="评审", group_query="评审群"),
        oauth=None, dws_mcp=None, on_followup=on_followup,
    )
    assert result.status == "partial" and result.hits == (hit,) and not result.followup_keyword
    observe.assert_called_once()
    on_followup.assert_not_called()
