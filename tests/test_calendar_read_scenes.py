from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eureka.agent.planner import CALENDAR_ZONE
from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
from eureka.tasks.calendar_read_reply import displayed_calendar_refs, format_calendar_reply
from eureka.tasks.calendar_read_scenes import _scene, open_slots
from eureka.tools.gateway_calendar import read_own_calendar_detail


@pytest.mark.parametrize(("question", "expected"), [
    ("帮我看一下第一场会议的详情？", ("detail", 1)),
    ("刚才日程列表第10条日程参会人", ("detail", 10)),
    ("明天下午有没有一个一小时的空档", ("availability", (1, (12, 18), 60))),
    ("后天上午90分钟空闲时间段", ("availability", (2, (9, 12), 90))),
    ("第一场会议改到下午四点", None),
    ("查看第一场会议的入会链接", None),
    ("明天下午有空，帮我安排和张三开会", None),
    ("明天下午的时间段", None),
])
def test_calendar_scene_is_explicit_and_never_intercepts_writes(question, expected):
    assert _scene(question) == expected


def test_calendar_numbers_reject_partial_or_ambiguous_lists():
    early = datetime(2026, 12, 2, 2, tzinfo=timezone.utc)
    late = early + timedelta(days=1)
    dates = (early.date(), late.date())
    events = (CalendarEvent("b", late, late + timedelta(hours=1), "稍晚"),
              CalendarEvent("a", early, early + timedelta(hours=1), "较早"))
    assert displayed_calendar_refs(CalendarResult("ok", events), dates) == ["a", "b"]
    assert "〔1〕12-02 10:00 较早" in format_calendar_reply(
        CalendarResult("ok", events), authorized=True, date_range=dates)
    partial = format_calendar_reply(CalendarResult("partial", events), authorized=True, date_range=dates)
    assert "已查到 2 项，部分结果" in partial and "共 2 项" not in partial and "〔1〕" not in partial
    many = tuple(CalendarEvent(str(i), early, late, f"会议{i}") for i in range(11))
    truncated = format_calendar_reply(CalendarResult("ok", many), authorized=True, date_range=dates)
    assert "共 11 项" in truncated and "仅展示前 10 项" in truncated and "会议10" not in truncated
    assert not displayed_calendar_refs(CalendarResult("partial", events), dates)
    assert not displayed_calendar_refs(CalendarResult("ok", (events[0], events[0])), dates)


def test_availability_merges_overlapping_timed_events_and_handles_all_day_end_exclusively():
    def stamp(hour, minute=0):
        return datetime(2026, 12, 18, hour, minute, tzinfo=CALENDAR_ZONE)
    start, end = stamp(9, 20), stamp(18)
    events = (
        CalendarEvent("all-day-yesterday", date(2026, 12, 17), date(2026, 12, 18), "昨日全天"),
        CalendarEvent("b", stamp(10, 30), stamp(12), "重叠2"),
        CalendarEvent("a", stamp(10), stamp(11), "重叠1"),
        CalendarEvent("c", stamp(17), stamp(21), "超出窗口"),
    )
    assert open_slots(events, start, end, 30) == [(start, stamp(10)), (stamp(12), stamp(17))]
    assert open_slots(events + (CalendarEvent("busy", date(2026, 12, 18), date(2026, 12, 19), "全天"),),
                      start, end, 30) == []
    with pytest.raises(ValueError):
        open_slots((CalendarEvent("naive", start.replace(tzinfo=None), end.replace(tzinfo=None), "无时区"),),
                   start, end, 30)


@pytest.mark.parametrize(("status", "id_", "reader", "source_ref", "expected"), [
    ("confirmed", "verified", "A", "bound", "ok"),
    ("CANCELED", "verified", "A", "bound", "unavailable"),
    ("confirmed", "another", "A", "bound", "unavailable"),
    ("confirmed", "verified", "B", "bound", "denied"),
    ("confirmed", "verified", "A", "replacement", "unavailable"),
])
def test_gateway_checks_pilot_grant_and_returned_id_and_discards_raw_detail(
    monkeypatch, status, id_, reader, source_ref, expected,
):
    conn = SimpleNamespace(transaction=nullcontext)
    oauth = SimpleNamespace(binding=SimpleNamespace(tenant_id="T", installation_id="I"),
                            cipher=None, client_id="fixture", client_secret="fixture")
    lease = SimpleNamespace(tenant="T", installation="I")
    source = SimpleNamespace(credential_ref=source_ref)
    resolve = Mock(return_value=source)
    fetch = Mock(return_value={
        "id": id_, "summary": "检查\n会议", "status": status, "isAllDay": False,
        "start": {"dateTime": "2026-12-19T10:00:00+08:00"},
        "end": {"dateTime": "2026-12-19T11:00:00+08:00"},
        "location": {"displayName": "会议室", "address": "未展示"},
        "attendees": [{"displayName": "测试同事", "id": "do-not-display", "email": "private@example.test"}],
        "description": "do-not-display", "joinUrl": "do-not-display",
    })
    monkeypatch.setattr("eureka.tools.gateway.profile_subject", lambda *_: "A")
    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar", resolve)
    monkeypatch.setattr("eureka.tools.gateway.fetch_calendar_event_detail", fetch)
    result = read_own_calendar_detail(conn, oauth, lease, "verified", pilot_actor=reader, expected_ref="bound")
    assert result["status"] == expected
    if expected == "ok":
        assert result == {"status": "ok", "title": "检查 会议", "location": "会议室",
                          "time": "2026-12-19 10:00-11:00", "names": ["测试同事"]}
        fetch.assert_called_once_with(source, "verified")
    if reader != "A":
        resolve.assert_not_called()
    if reader != "A" or source_ref != "bound":
        fetch.assert_not_called()
