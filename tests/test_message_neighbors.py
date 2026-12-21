from datetime import date, datetime, timedelta, timezone

import pytest

from eureka.identity.authorization import Principal
from eureka.tasks.group_messages_reply import format_group_messages_reply
from eureka.tasks.message_neighbors import bounded_neighbors, requested_position
from eureka.tools.gateway_messages import GroupMessagesOutcome
from eureka.workplace.retrieval import Evidence, SearchScope


DAY = date(2026, 12, 18)
SCOPE = SearchScope("T", "I", "message", "g")
PRINCIPAL = Principal("T", "I", "A")
FIRST = datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc)


def _row(i, *, scope=SCOPE, when=None):
    return Evidence(scope, f"m-{i}", when or FIRST + timedelta(minutes=i), "成员", f"原文{i}")


def _bounded(rows, *, status="ok"):
    result = GroupMessagesOutcome(status, "项目群", messages=tuple(rows), date_range=(DAY, DAY))
    return bounded_neighbors(result, anchor="m-5", group_ref="g", principal=PRINCIPAL, day=DAY)


@pytest.mark.parametrize(("text", "position"), [
    ("看看刚才第 2 条消息的上下文？", 2),
    ("第十二条消息前后说了什么", 12),
    ("第十五条的上下文", 15),
    ("第16条消息的上下文", None),
    ("把第2条消息的上下文发到群", None),
    ("查项目群第2条上下文", None),
])
def test_only_exact_read_only_followup_is_selected(text, position):
    assert requested_position(text) == position


def test_no_match_only_when_complete_and_never_prints_unrelated_rows():
    assert _bounded([_row(4)]).status == "no_match"
    partial = _bounded([_row(4)], status="partial")
    assert partial.status == "partial" and not partial.messages


def test_verified_window_uses_beijing_day_and_marks_only_the_anchor():
    result = _bounded([_row(i) for i in range(1, 11)])
    assert [item.resource_ref for item in result.messages] == [f"m-{i}" for i in range(2, 9)]
    body = format_group_messages_reply(result, authorized=True, today=DAY)
    assert "消息上下文" in body and "所选消息）：原文5" in body
    assert "原文1\n" not in body and "原文9" not in body


@pytest.mark.parametrize("rows", [
    [_row(4), _row(5), _row(5)],
    [_row(5), _row(4)],
    [_row(5), _row(6, scope=SearchScope("T", "I", "message", "foreign"))],
    [_row(5), _row(6, when=FIRST + timedelta(days=1))],
])
def test_wrong_group_date_order_or_ambiguous_anchor_fail_closed(rows):
    result = _bounded(rows)
    assert result.status == "unavailable" and not result.messages
