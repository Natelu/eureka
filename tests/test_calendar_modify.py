"""Unit tests for calendar update and cancel tools, request parsing, and event matching."""
from model_http import streamed

from dataclasses import replace
from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from eureka.agent.planner import (
    CALENDAR_CANCEL_TOOL, CALENDAR_MANAGE_FUNCTION, CALENDAR_UPDATE_TOOL,
    ChatPlanner, PlanningFailed,
)
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult, OwnCalendarSource
from eureka.integrations.dingtalk.calendar_freebusy import (
    AttendeeFreebusy, BusyInterval, FreebusyResult, with_reschedule_overlap,
)
from eureka.integrations.dingtalk.calendar_write import (
    CALENDAR_DETAIL_ATTENDEE_LIMIT, _request_body, calendar_delete_plan, calendar_meeting_guard,
    calendar_update_plan, fetch_calendar_event_detail,
)
from eureka.tasks.batch_selection import BatchOption, _execute_single_calendar_item
from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tools.gateway import resolve_calendar_modification

ACTOR = Principal("T", "I", "A")
SOURCE = OwnCalendarSource(ACTOR, "union-a", "primary-cal", "tok-a", lambda: True)


def test_calendar_event_detail_uses_provider_supported_attendee_limit(monkeypatch):
    detail = {
        "id": "evt-123", "summary": "测试会", "isAllDay": False,
        "attendees": [{"self": True, "id": "union-a"}],
    }
    provider_json = Mock(return_value=detail)
    monkeypatch.setattr("eureka.integrations.dingtalk.calendar_write._provider_json", provider_json)

    assert fetch_calendar_event_detail(SOURCE, "evt-123") == detail
    assert CALENDAR_DETAIL_ATTENDEE_LIMIT == 500
    assert provider_json.call_args.kwargs["params"] == {"maxAttendees": 500}

    too_many = {**detail, "attendees": [{"id": f"user-{index}", "self": False}
                                       for index in range(CALENDAR_DETAIL_ATTENDEE_LIMIT)]}
    assert calendar_meeting_guard(SOURCE, too_many) is None


def _mock_model_tool_call(name, arguments):
    return streamed(Mock(status_code=200, json=lambda: {
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            }]},
        }],
    }))


def test_calendar_update_and_delete_request_and_plan_roundtrip():
    update_json = serialize_calendar_request({
        "action": "update",
        "event_id": "evt-123",
        "original_summary": "旧评审会",
        "original_time_text": "2026-12-04 10:00-11:00",
        "summary": "新评审会",
        "is_all_day": False,
        "start": "2026-12-04T15:00:00+08:00",
        "end": "2026-12-04T16:00:00+08:00",
        "time_zone": "Asia/Shanghai",
        "location": "A会议室",
    })
    parsed = parse_calendar_request(update_json)
    assert parsed["action"] == "update"
    assert parsed["event_id"] == "evt-123"
    assert parsed["summary"] == "新评审会"
    assert parsed["location"] == "A会议室"

    plan = calendar_update_plan(
        SOURCE, event_id="evt-123", summary="新评审会",
        start=parsed["start"], end=parsed["end"], time_zone="Asia/Shanghai", location="A会议室",
    )
    body = _request_body(SOURCE, plan)
    assert body["id"] == "evt-123"
    assert body["summary"] == "新评审会"
    assert body["isAllDay"] is False
    assert body["location"] == {"displayName": "A会议室"}

    delete_json = serialize_calendar_request({
        "action": "delete",
        "event_id": "evt-456",
        "original_summary": "测试会议",
        "original_time_text": "2026-12-04 10:00-10:30",
    })
    del_parsed = parse_calendar_request(delete_json)
    assert del_parsed["action"] == "delete" and del_parsed["event_id"] == "evt-456"
    del_plan = calendar_delete_plan(SOURCE, event_id="evt-456")
    assert del_plan.resource.endswith("/events/evt-456")
    assert _request_body(SOURCE, del_plan) == {"id": "evt-456"}

    with pytest.raises(ValueError):
        parse_calendar_request(json.dumps({"action": "delete", "event_id": "evt-1"}))


def test_planner_exposes_and_validates_calendar_update_and_cancel(monkeypatch):
    planner = ChatPlanner("https://api.example.test/v1/chat/completions", "test-model", "test-key")

    # Disabled when calendar_write_enabled=False
    resp_cancel = _mock_model_tool_call(CALENDAR_MANAGE_FUNCTION, {
        "action": "cancel",
        "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "target_summary": "测试日程",
    })
    monkeypatch.setattr("requests.post", Mock(return_value=resp_cancel))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("取消明天测试日程", calendar_enabled=True, calendar_write_enabled=False)

    # Enabled: cancel via unified manage_my_calendar_events
    proposal = planner.plan_tool("取消明天测试日程", calendar_enabled=True, calendar_write_enabled=True)
    assert proposal.tool_id == CALENDAR_CANCEL_TOOL
    assert proposal.calendar_modify == {
        "action": "delete",
        "target_start_date": "2026-12-04",
        "target_end_date": "2026-12-04",
        "target_summary": "测试日程",
    }

    # Cancel rejects update-only fields
    bad_cancel = _mock_model_tool_call(CALENDAR_MANAGE_FUNCTION, {
        "action": "cancel",
        "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "offset_minutes": 60,
    })
    monkeypatch.setattr("requests.post", Mock(return_value=bad_cancel))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("取消明天日程", calendar_enabled=True, calendar_write_enabled=True)

    # Enabled: update with new_start_at only (duration preserved server-side)
    resp_update = _mock_model_tool_call(CALENDAR_MANAGE_FUNCTION, {
        "action": "update",
        "target_start_date": "2026-12-04",
        "target_end_date": "2026-12-04",
        "target_summary": "评审会",
        "target_start_time": "10:00",
        "new_start_at": "2026-12-04T15:00:00+08:00",
        "new_location": "B会议室",
    })
    monkeypatch.setattr("requests.post", Mock(return_value=resp_update))
    update_prop = planner.plan_tool("把明天10点的评审会改到下午3点，地点B会议室",
                                    calendar_enabled=True, calendar_write_enabled=True)
    assert update_prop.tool_id == CALENDAR_UPDATE_TOOL
    assert update_prop.calendar_modify["new_start_at"] == "2026-12-04T15:00:00+08:00"
    assert "new_end_at" not in update_prop.calendar_modify
    assert update_prop.calendar_modify["new_location"] == "B会议室"

    # Reject update with zero changed fields
    bad_update = _mock_model_tool_call(CALENDAR_MANAGE_FUNCTION, {
        "action": "update",
        "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "target_summary": "评审会",
    })
    monkeypatch.setattr("requests.post", Mock(return_value=bad_update))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("改一下评审会", calendar_enabled=True, calendar_write_enabled=True)


def test_resolve_calendar_modification_matching_disambiguation_and_safety(monkeypatch):
    mock_conn = Mock()
    mock_conn.transaction.return_value = Mock(__enter__=Mock(), __exit__=Mock(return_value=False))
    oauth = SimpleNamespace(
        binding=SimpleNamespace(tenant_id="T", installation_id="I"),
        cipher=object(), client_id="cid", client_secret="sec",
    )
    lease = SimpleNamespace(tenant="T", installation="I", task_id="task-1")
    monkeypatch.setattr("eureka.tools.gateway.profile_subject", lambda _c, _l: "A")

    ev1 = CalendarEvent(
        ref="evt-1",
        start=datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc),   # 10:00 Beijing
        end=datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc),    # 11:30 Beijing (90 min)
        summary="评审会",
    )
    ev2 = CalendarEvent(
        ref="evt-2",
        start=datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc),   # 14:00 Beijing
        end=datetime(2026, 12, 4, 7, 0, tzinfo=timezone.utc),
        summary="评审会",
    )
    fake_source = Mock(principal=ACTOR)
    fake_source.list_events.return_value = CalendarResult("ok", (ev1, ev2))
    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar", lambda *a, **kw: fake_source)

    # 1. No match -> notice
    kind, msg = resolve_calendar_modification(mock_conn, oauth, lease, {
        "action": "delete", "target_start_date": "2026-12-04",
        "target_end_date": "2026-12-04", "target_summary": "不存在",
    }, pilot_actor="A")
    assert kind == "notice" and "未找到" in msg

    # 2. Ambiguous (2 matches) -> notice listing both
    kind, msg = resolve_calendar_modification(mock_conn, oauth, lease, {
        "action": "delete", "target_start_date": "2026-12-04",
        "target_end_date": "2026-12-04", "target_summary": "评审会",
    }, pilot_actor="A")
    assert kind == "notice" and "找到多条" in msg and "10:00-11:30" in msg and "14:00-15:00" in msg

    # 3. Disambiguated by target_start_time + multi-attendee safety block
    with patch("eureka.tools.gateway.fetch_calendar_event_detail", return_value={
        "id": "evt-1", "summary": "评审会", "isAllDay": False,
        "attendees": [{"self": True}, {"self": False, "id": "colleague"}],
    }):
        kind, msg = resolve_calendar_modification(mock_conn, oauth, lease, {
            "action": "delete", "target_start_date": "2026-12-04",
            "target_end_date": "2026-12-04", "target_summary": "评审会", "target_start_time": "10:00",
        }, pilot_actor="A")
    assert kind == "notice" and "其他参与人" in msg

    # 4. Disambiguated single-person timed update with new_start_at only -> preserves 90 min duration!
    with patch("eureka.tools.gateway.fetch_calendar_event_detail", return_value={
        "id": "evt-1", "summary": "评审会", "isAllDay": False,
        "start": {"dateTime": "2026-12-04T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": "2026-12-04T11:30:00+08:00", "timeZone": "Asia/Shanghai"},
        "attendees": [{"self": True}],
        "organizer": {"self": True},
    }):
        kind, payload = resolve_calendar_modification(mock_conn, oauth, lease, {
            "action": "update", "target_start_date": "2026-12-04",
            "target_end_date": "2026-12-04", "target_summary": "评审会",
            "target_start_time": "10:00", "new_start_at": "2026-12-04T15:00:00+08:00",
        }, pilot_actor="A")
    assert kind == "proposal"
    parsed = parse_calendar_request(payload)
    assert parsed["action"] == "update" and parsed["event_id"] == "evt-1"
    assert parsed["start"].isoformat() == "2026-12-04T15:00:00+08:00"
    assert parsed["end"].isoformat() == "2026-12-04T16:30:00+08:00"

    # 5. Vague/generic target ('取消明天的会议' without exact title) lists candidates when 2 exist,
    #    or directly builds proposal when only 1 event exists on that day!
    kind, msg = resolve_calendar_modification(mock_conn, oauth, lease, {
        "action": "delete", "target_start_date": "2026-12-04",
        "target_end_date": "2026-12-04", "target_summary": "会议",
    }, pilot_actor="A")
    assert kind == "notice" and "找到多条日程" in msg and "10:00-11:30" in msg

    fake_source.list_events.return_value = CalendarResult("ok", (ev1,))
    with patch("eureka.tools.gateway.fetch_calendar_event_detail", return_value={
        "id": "evt-1", "summary": "评审会", "isAllDay": False, "attendees": [{"self": True}],
    }):
        kind, payload = resolve_calendar_modification(mock_conn, oauth, lease, {
            "action": "delete", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
        }, pilot_actor="A")
    assert kind == "proposal" and parse_calendar_request(payload)["event_id"] == "evt-1"

    lookups = fake_source.list_events.call_count
    fake_source.credential_ref = "replacement-ref"
    kind, _ = resolve_calendar_modification(mock_conn, oauth, lease, {
        "action": "delete", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
    }, pilot_actor="A", expected_ref="original-ref")
    assert kind == "notice" and fake_source.list_events.call_count == lookups

@pytest.mark.parametrize("scenario", ["shift", "lost_attendee", "cancel", "changed", "location", "description", "not_organizer", "recurring",
                                      "attendee_limit_reached"])
def test_batch_meeting_mutation_rechecks_original_and_verifies_each_item(monkeypatch, scenario):
    original = {
        "id": "evt-meeting", "summary": "测试评审会", "isAllDay": False,
        "organizer": {"id": "union-a", "self": True},
        "start": {"dateTime": "2026-12-04T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": "2026-12-04T11:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "attendees": [{"id": "union-a", "self": True}, {"id": "union-b", "self": False}],
    }
    guard = calendar_meeting_guard(SOURCE, original)
    assert guard is not None and guard["count"] == 1
    action = "delete" if scenario == "cancel" else "update"
    request = {"action": action, "event_id": original["id"], "meeting_guard": guard,
               "original_summary": original["summary"], "original_time_text": "12-04 10:00-11:00"}
    if action == "update":
        request.update(summary=original["summary"], start="2026-12-04T11:00:00+08:00",
                       end="2026-12-04T12:00:00+08:00", time_zone="Asia/Shanghai",
                       freebusy_note="存在冲突：测试同事（时段冲突）")
    item = BatchOption("opt_1", "测试评审会", serialize_calendar_request(request))
    snapshot = original.copy()
    if scenario == "changed":
        snapshot["attendees"] = original["attendees"] + [{"id": "union-c", "self": False}]
    elif scenario == "location":
        snapshot["location"] = {"displayName": "新会议室"}
    elif scenario == "description":
        snapshot["description"] = "更新后的会议说明"
    elif scenario == "not_organizer":
        snapshot["organizer"] = {"id": "union-b", "self": False}
    elif scenario == "recurring":
        snapshot["seriesMasterId"] = "series-1"
    elif scenario == "attendee_limit_reached":
        # The original participant IDs alone do not prove completeness at the limit.
        snapshot["attendees"] = original["attendees"] * (CALENDAR_DETAIL_ATTENDEE_LIMIT // 2)
    updated = {**original,
               "start": {**original["start"], "dateTime": request.get("start")},
               "end": {**original["end"], "dateTime": request.get("end")}}
    if scenario == "lost_attendee":
        updated["attendees"] = original["attendees"][:1]
    final = Mock(status_code=404) if action == "delete" else Mock(status_code=200, json=lambda: updated)
    get = Mock(side_effect=[Mock(status_code=200, json=lambda: snapshot), final])
    put = Mock(return_value=Mock(status_code=200, json=lambda: {"id": original["id"]}))
    delete = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr("requests.put", put)
    monkeypatch.setattr("requests.delete", delete)

    status, _ = _execute_single_calendar_item(SOURCE, item)
    assert get.call_args_list[0].kwargs["params"] == {"maxAttendees": 500}
    if scenario in ("changed", "location", "description", "not_organizer", "recurring", "attendee_limit_reached"):
        assert status == "failed" and get.call_count == 1
        put.assert_not_called()
        delete.assert_not_called()
    elif action == "delete":
        assert status == "verified" and get.call_count == 2
        delete.assert_called_once()
        put.assert_not_called()
    else:
        assert status == ("unknown" if scenario == "lost_attendee" else "verified")
        put.assert_called_once()
        delete.assert_not_called()
        assert set(put.call_args.kwargs["json"]) == {"id", "isAllDay", "start", "end"}
        assert get.call_count == 2


def test_reschedule_busy_overlap_distinguishes_original_meeting_from_new_conflicts():
    def point(hour, minute=0):
        return datetime(2026, 12, 4, hour, minute, tzinfo=timezone.utc)

    before = FreebusyResult("ok", (
        AttendeeFreebusy("a", "测试同事甲", "busy", (BusyInterval(point(9), point(10)),)),
        AttendeeFreebusy("b", "测试同事乙", "busy", (BusyInterval(point(10, 15), point(10, 30)),)),
        AttendeeFreebusy("c", "测试同事丙", "free"),
    ))
    summary = with_reschedule_overlap(before, point(9, 30), point(10, 30), point(9), point(10)).summary_line()
    assert summary.startswith("存在冲突：测试同事乙")
    assert "可能冲突：测试同事甲（与原会议时间重叠）" in summary
    assert "测试同事丙" not in summary and "另有 1 人空闲" in summary


def test_batch_create_does_not_verify_after_revocation_during_readback(monkeypatch):
    active = True
    source = replace(SOURCE, grant_is_current=lambda: active)
    item = BatchOption("opt_1", "测试会", serialize_calendar_request({
        "summary": "测试会", "start": "2026-12-04T10:00:00+08:00", "end": "2026-12-04T11:00:00+08:00",
        "time_zone": "Asia/Shanghai",
    }))
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"id": "evt"}))

    def readback(*_args, **_kwargs):
        nonlocal active
        active = False
        return Mock(status_code=200, json=lambda: post.call_args.kwargs["json"] | {"id": "evt", "attendees": []})

    monkeypatch.setattr("requests.post", post)
    monkeypatch.setattr("requests.get", readback)
    assert _execute_single_calendar_item(source, item)[0] == "unknown"
    post.assert_called_once()
