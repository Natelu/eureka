"""Scope and replay checks migrated from the scene-based branch."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from alembic.script import ScriptDirectory

from eureka.agent.planner import PlanningFailed
from eureka.integrations.dingtalk.dws_messages import DEFAULT_SEARCH_DAYS, MessageSearchHit
from eureka.tasks.agent_message_search import validate_search_observation
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tools.gateway import MessageSearchOutcome
from eureka.tools.group_tools import MESSAGE_SEARCH, bind_explicit_message_keyword

DAY = date(2026, 12, 18)
SPAN = (DAY - timedelta(days=DEFAULT_SEARCH_DAYS - 1), DAY)
ARGS = {"keyword": "ExactKey", "group_name": "合成群", "sender_name": "甲"}
HIT = MessageSearchHit("msg", "group", "合成群", False, datetime(2026, 12, 18, tzinfo=timezone.utc), "甲", "ExactKey")
RESULT = MessageSearchOutcome("ok", "ExactKey", "合成群", "甲", hits=(HIT,), group_ref="group", date_range=SPAN)


def test_single_migration_line_keeps_goal_and_clear_history():
    script = ScriptDirectory("migrations")
    assert len(script.get_heads()) == 1
    assert {"0059_agent_goals", "0062_clear_private_memory", "0063_ops_admin"} <= {
        rev.revision for rev in script.walk_revisions()
    }


def test_followup_search_cannot_replace_an_explicit_term_with_a_group_name():
    proposal = MESSAGE_SEARCH.parse_arguments({"group_name": "机器人测试群", "keyword": "机器人"})
    request = "在「机器人测试群」里搜索包含「测试」的消息"
    assert bind_explicit_message_keyword(proposal, request).message_keyword == "测试"
    assert bind_explicit_message_keyword(proposal, "看看「机器人测试群」里关于机器人部署的消息") == proposal


@pytest.mark.parametrize("change", [
    {"keyword": "exactkey"}, {"sender_name": "乙"}, {"group_ref": "other"},
    {"date_range": (DAY, DAY)}, {"hits": (replace(HIT, single_chat=True),)},
    {"hits": (HIT, replace(HIT, open_conversation_id="other"))},
])
def test_group_read_rejects_drift_before_reporting_or_drafting(change):
    action = MESSAGE_SEARCH.parse_arguments(ARGS)
    out = validate_search_observation(replace(RESULT, **change), action, "group", DAY)
    assert out.status == "unavailable" and not out.hits


def test_bound_read_preserves_partial_and_single_date():
    action = MESSAGE_SEARCH.parse_arguments(dict(ARGS, start_date=DAY.isoformat()))
    partial = replace(RESULT, status="partial", date_range=(DAY, DAY))
    assert validate_search_observation(partial, action, "group", DAY) == partial
    assert validate_search_observation(RESULT, MESSAGE_SEARCH.parse_arguments(ARGS), "group", DAY) == RESULT


def test_unscoped_search_can_still_return_private_hits():
    action = MESSAGE_SEARCH.parse_arguments({"keyword": "ExactKey"})
    out = replace(RESULT, group_ref=None, group_name="", sender_name="", hits=(replace(HIT, single_chat=True),))
    assert validate_search_observation(out, action, None, DAY) == out


def test_private_history_cannot_be_approximated_by_a_placeholder_and_sender():
    with pytest.raises(ValueError):
        MESSAGE_SEARCH.parse_arguments({"keyword": " 的 ", "sender_name": "甲"})
    assert MESSAGE_SEARCH.parse_arguments({"keyword": "预算", "sender_name": "甲"}).message_sender == "甲"
    assert MESSAGE_SEARCH.parse_arguments({"keyword": "的"}).message_keyword == "的"


def test_fixed_tool_rejects_checkpoint_that_returns_another_scope():
    changed = MESSAGE_SEARCH.parse_arguments(dict(ARGS, group_name="其他群"))
    with pytest.raises(PlanningFailed):
        checkpoint_fixed_tool(Mock(return_value=changed), MESSAGE_SEARCH, ARGS)


def test_invalid_fixed_contract_is_rejected_before_checkpoint():
    other = replace(MESSAGE_SEARCH, tool_id="different")
    checkpoint = Mock()
    with pytest.raises(PlanningFailed):
        checkpoint_fixed_tool(checkpoint, other, ARGS)
    checkpoint.assert_not_called()


@pytest.mark.parametrize("keyword,expected", [("ExactKey", "ok"), ("other", "unavailable")])
def test_replayed_group_search_binds_original_beijing_day(monkeypatch, keyword, expected):
    from eureka.tasks import agent_message_search as search

    execution = SimpleNamespace(principal=object(), credential_ref=object(),
                                received_at=datetime(2026, 12, 17, 16, 1, tzinfo=timezone.utc))
    replay = Mock(return_value=replace(RESULT, keyword=keyword))
    upstream = Mock(side_effect=AssertionError("must not dispatch when replaying evidence"))
    monkeypatch.setattr(search, "_checkpoint_search", replay)
    monkeypatch.setattr(search, "search_messages", upstream)
    result = search.observe_scoped_message_search(
        None, None, None, execution, MESSAGE_SEARCH.parse_arguments(ARGS), None, None, group_ref="group",
    )
    assert result.status == expected
    assert result.hits == ((HIT,) if expected == "ok" else ())
    replay.assert_called_once()
    upstream.assert_not_called()
