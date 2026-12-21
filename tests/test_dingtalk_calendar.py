from model_http import streamed

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.workplace.query import DateRange

ACTOR = Principal("tenant", "installation", "employee")
START = datetime(2026, 11, 28, tzinfo=timezone.utc)
DATES = DateRange(START, START + timedelta(days=2), "Asia/Shanghai")
SOURCE = OwnCalendarSource(ACTOR, "calendar-user", "main-calendar", "fixture-token", lambda: True)


def response(events, *, cursor=None, code=200):
    return Mock(status_code=code, json=lambda: {"events": events, "nextToken": cursor})


def event(start, end, *, all_day=False, ref="event"):
    field = "date" if all_day else "dateTime"
    return {"id": ref, "summary": "synthetic title", "isAllDay": all_day,
            "start": {field: start}, "end": {field: end}, "description": "omitted"}


def test_own_calendar_paginates_timed_and_all_day_events(monkeypatch):
    timed = event("2026-11-28T11:00:00+08:00", "2026-11-28T12:00:00+08:00")
    day = event("2026-11-28", "2026-11-29", all_day=True, ref="all-day")
    http = Mock(side_effect=[response([timed], cursor="server-token"), response([timed, day])])
    monkeypatch.setattr("requests.get", http)
    result = SOURCE.list_events(ACTOR, DATES)
    assert result.status == "ok"
    first, second = result.events
    assert first.start == START + timedelta(hours=3)
    assert (second.start, second.end) == (date(2026, 11, 28), date(2026, 11, 29))
    assert "synthetic title" not in repr(result) and "fixture-token" not in repr(SOURCE)
    initial, followup = http.call_args_list
    assert initial.args == ("https://api.dingtalk.com/v1.0/calendar/users/calendar-user/calendars/main-calendar/eventsview",)
    assert initial.kwargs["params"]["timeMin"] == START.isoformat()
    assert initial.kwargs["params"]["timeMax"] == DATES.end_utc.isoformat()
    assert initial.kwargs["allow_redirects"] is False
    assert followup.kwargs["params"] == initial.kwargs["params"] | {"nextToken": "server-token"}


@pytest.mark.parametrize("actor", [replace(ACTOR, actor="other"), replace(ACTOR, installation="other")])
def test_other_actor_does_not_call_provider(monkeypatch, actor):
    http = Mock()
    monkeypatch.setattr("requests.get", http)
    assert SOURCE.list_events(actor, DATES).status == "denied"
    http.assert_not_called()


@pytest.mark.parametrize("page, status", [
    (response([]), "no_match"),
    (Mock(status_code=200, json=lambda: {"requestId": "req-empty"}), "no_match"),
    (Mock(status_code=200, json=lambda: {"requestId": "req-error", "code": "fixture-error"}), "unavailable"),
    (Mock(status_code=200, json=lambda: {"requestId": "req-unknown", "response": {}}), "unavailable"),
    (Mock(status_code=200, json=lambda: {}), "unavailable"),
    (response(None), "unavailable"),
    (response([], code=429), "unavailable"),
    (response([], code=403), "denied"),
    (response([event("2026-11-28T11:00:00", "2026-11-28T12:00:00")]), "unavailable"),
])
def test_empty_denied_and_unverifiable_results_remain_distinct(monkeypatch, page, status):
    monkeypatch.setattr("requests.get", Mock(return_value=page))
    result = SOURCE.list_events(ACTOR, DATES)
    assert result.status == status and not result.events


def test_cancelled_instances_do_not_hide_live_meetings_or_block_free_time(monkeypatch):
    live = event("2026-11-28T11:00:00+08:00", "2026-11-28T12:00:00+08:00")
    cancelled = dict(live, status="cancelled", id="cancelled-instance")
    http = Mock(side_effect=[response([cancelled]), response([cancelled], cursor="next"), response([live])])
    monkeypatch.setattr("requests.get", http)
    empty = SOURCE.list_events(ACTOR, DATES)
    assert empty.status == "no_match" and not empty.events
    result = SOURCE.list_events(ACTOR, DATES)
    assert result.status == "ok" and [item.ref for item in result.events] == ["event"]


def test_repeated_cursor_is_partial(monkeypatch):
    monkeypatch.setattr("requests.get", Mock(return_value=response([], cursor="repeat")))
    assert SOURCE.list_events(ACTOR, DATES).status == "partial"


def test_revoked_during_request_discards_page(monkeypatch):
    check = Mock(side_effect=[True, False])
    http = Mock(return_value=response([event("2026-11-28", "2026-11-29", all_day=True)], cursor="next"))
    monkeypatch.setattr("requests.get", http)
    result = replace(SOURCE, grant_is_current=check).list_events(ACTOR, DATES)
    assert result.status == "denied" and not result.events
    http.assert_called_once()


def test_calendar_read_gateway_admits_only_configured_employee(monkeypatch):
    from types import SimpleNamespace

    from eureka.tools.gateway import read_calendar_pilot

    oauth = SimpleNamespace(binding=SimpleNamespace(tenant_id=ACTOR.tenant, installation_id=ACTOR.installation),
                            cipher=object(), client_id="fixture-app", client_secret="fixture-secret")
    resolve = Mock(return_value=SOURCE)
    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar", resolve)
    http = Mock(return_value=response([]))
    monkeypatch.setattr("requests.get", http)

    assert read_calendar_pilot(None, oauth, ACTOR, DATES, pilot_actor=None).status == "denied"
    assert read_calendar_pilot(None, oauth, ACTOR, DATES, pilot_actor="other").status == "denied"
    resolve.assert_not_called()
    http.assert_not_called()

    assert read_calendar_pilot(None, oauth, ACTOR, DATES, pilot_actor=ACTOR.actor).status == "no_match"
    resolve.assert_called_once_with(None, ACTOR, oauth.cipher, "fixture-app", "fixture-secret",
                                    admitted=True, expected_ref=None)
    http.assert_called_once()


def test_planner_supports_bounded_calendar_date_range_and_rejects_injection(monkeypatch):
    import json

    from eureka.agent.planner import CALENDAR_RANGE_FUNCTION, ChatPlanner, PlanningFailed, ToolProposal
    from eureka.tools.gateway import CALENDAR_RANGE_TOOL

    def mock_reply(arguments, *, name=CALENDAR_RANGE_FUNCTION):
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"tool_calls": [{
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }]},
            }],
        }))

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    post = Mock(return_value=mock_reply({"start_date": "2026-12-02", "end_date": "2026-12-08"}))
    monkeypatch.setattr("requests.post", post)

    proposal = planner.plan_tool("我下周有什么日程？", calendar_enabled=True, today=date(2026, 12, 1))
    assert proposal == ToolProposal(CALENDAR_RANGE_TOOL, date(2026, 12, 2), date(2026, 12, 8))
    body = post.call_args.kwargs["json"]
    assert "2026-12-01 (Tuesday)" in body["messages"][0]["content"]
    tool_names = [item["function"]["name"] for item in body["tools"]]
    assert CALENDAR_RANGE_FUNCTION in tool_names

    # Calendar tool must not be advertised or accepted when disabled for the actor.
    with pytest.raises(PlanningFailed):
        planner.plan_tool("明天日程", calendar_enabled=False, today=date(2026, 12, 1))

    # 14 inclusive days (Dec 1 .. Dec 14) is allowed; 15 days and invalid/injected payloads are rejected.
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply({"start_date": "2026-12-01", "end_date": "2026-12-14"})))
    assert planner.plan_tool("两周日程", calendar_enabled=True, today=date(2026, 12, 1)) == ToolProposal(
        CALENDAR_RANGE_TOOL, date(2026, 12, 1), date(2026, 12, 14),
    )

    for bad_args in (
        {"start_date": "2026-12-01", "end_date": "2026-12-15"},
        {"start_date": "2026-12-05", "end_date": "2026-12-04"},
        {"start_date": "2026-02-30", "end_date": "2026-03-01"},
        {"start_date": "2026-12-02", "end_date": "2026-12-02", "actor": "B"},
        {"start_date": "2026-12-02"},
        {},
    ):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(bad_args)))
        with pytest.raises(PlanningFailed):
            planner.plan_tool("bad range", calendar_enabled=True, today=date(2026, 12, 1))


def test_read_calendar_range_converts_beijing_days_to_utc_and_rejects_invalid_bounds(monkeypatch):
    from types import SimpleNamespace

    from eureka.tools.gateway import read_calendar_range

    lease = SimpleNamespace(tenant=ACTOR.tenant, installation=ACTOR.installation)
    conn = Mock()
    conn.transaction.return_value = Mock(__enter__=Mock(), __exit__=Mock(return_value=False))
    monkeypatch.setattr("eureka.tools.gateway.profile_subject", Mock(return_value=ACTOR.actor))
    captured = {}

    def fake_pilot(_conn, _oauth, principal, dates, *, pilot_actor, expected_ref):
        captured["principal"] = principal
        captured["dates"] = dates
        captured["pilot_actor"] = pilot_actor
        return Mock(status="no_match")

    monkeypatch.setattr("eureka.tools.gateway.read_calendar_pilot", fake_pilot)
    res = read_calendar_range(conn, object(), lease, date(2026, 12, 2), date(2026, 12, 4), pilot_actor=ACTOR.actor)
    assert res.status == "no_match"
    assert captured["principal"] == ACTOR
    assert captured["dates"].start_utc == datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc)
    assert captured["dates"].end_utc == datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)

    for bad_start, bad_end in (
        (date(2026, 12, 5), date(2026, 12, 4)),
        (date(2026, 12, 1), date(2026, 12, 15)),
        (datetime(2026, 12, 1), date(2026, 12, 1)),
    ):
        with pytest.raises(ValueError):
            read_calendar_range(conn, object(), lease, bad_start, bad_end, pilot_actor=ACTOR.actor)


def test_planner_validates_calendar_and_todo_write_proposals_strictly(monkeypatch):
    import json

    from eureka.agent.planner import (
        CALENDAR_PROPOSE_FUNCTION,
        CALENDAR_PROPOSE_TOOL,
        TODO_PROPOSE_FUNCTION,
        TODO_PROPOSE_TOOL,
        ChatPlanner,
        PlanningFailed,
        ToolProposal,
    )

    def mock_reply(name, arguments):
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"tool_calls": [{
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }]},
            }],
        }))

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")

    # Calendar write proposal: valid when admitted, rejected when disabled or invalid/injected.
    valid_cal = {
        "start_at": "2026-12-02T10:00:00+08:00",
        "end_at": "2026-12-02T10:30:00+08:00",
        "summary": "评审会",
    }
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(CALENDAR_PROPOSE_FUNCTION, valid_cal)))
    assert planner.plan_tool(
        "明天上午10点到10点半建个评审会", calendar_write_enabled=True, today=date(2026, 12, 1),
    ) == ToolProposal(
        CALENDAR_PROPOSE_TOOL,
        calendar_request="2026-12-02T10:00:00+08:00 2026-12-02T10:30:00+08:00 Asia/Shanghai 评审会",
    )
    with pytest.raises(PlanningFailed):
        planner.plan_tool("明天上午10点建会", calendar_write_enabled=False, today=date(2026, 12, 1))

    for bad_cal in (
        valid_cal | {"attendees": ["B"]},
        valid_cal | {"start_at": "2026-12-02T10:00:00Z"},
        valid_cal | {"end_at": "2026-12-02T09:30:00+08:00"},
        valid_cal | {"summary": "  "},
        valid_cal | {"summary": "bad\nline"},
    ):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(CALENDAR_PROPOSE_FUNCTION, bad_cal)))
        with pytest.raises(PlanningFailed):
            planner.plan_tool("bad cal", calendar_write_enabled=True, today=date(2026, 12, 1))

    # Todo write proposal: valid when admitted, rejected when disabled or invalid/injected.
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(TODO_PROPOSE_FUNCTION, {"subject": "提交周报"})))
    assert planner.plan_tool(
        "帮我建一个待办提交周报", todo_write_enabled=True, today=date(2026, 12, 1),
    ) == ToolProposal(TODO_PROPOSE_TOOL, todo_subject="提交周报")
    with pytest.raises(PlanningFailed):
        planner.plan_tool("帮我建个待办", todo_write_enabled=False, today=date(2026, 12, 1))

    for bad_todo in (
        {"subject": "提交周报", "assignee": "B"},
        {"subject": "   "},
        {"subject": "x" * 121},
        {"subject": "line1\nline2"},
    ):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(TODO_PROPOSE_FUNCTION, bad_todo)))
        with pytest.raises(PlanningFailed):
            planner.plan_tool("bad todo", todo_write_enabled=True, today=date(2026, 12, 1))


def test_planner_and_request_support_tier2_calendar_options_without_guessing(monkeypatch):
    import json

    from eureka.agent.planner import CALENDAR_PROPOSE_FUNCTION, CALENDAR_PROPOSE_TOOL, ChatPlanner, PlanningFailed
    from eureka.integrations.dingtalk.calendar_write import _request_body, calendar_write_plan
    from eureka.tasks.calendar_request import parse_calendar_request

    def mock_reply(arguments):
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"tool_calls": [{
                    "type": "function",
                    "function": {"name": CALENDAR_PROPOSE_FUNCTION, "arguments": json.dumps(arguments)},
                }]},
            }],
        }))

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")

    # 1. Plain timed event: MUST NOT add any optional fields.
    plain_args = {
        "summary": "评审会",
        "is_all_day": False,
        "start_at": "2026-12-02T10:00:00+08:00",
        "end_at": "2026-12-02T10:30:00+08:00",
    }
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(plain_args)))
    plain = planner.plan_tool("明天上午10点到10点半建个评审会", calendar_write_enabled=True, today=date(2026, 12, 1))
    assert plain.tool_id == CALENDAR_PROPOSE_TOOL
    parsed_plain = parse_calendar_request(plain.calendar_request)
    assert set(parsed_plain.keys()) == {"summary", "start", "end", "time_zone"}
    plain_plan = calendar_write_plan(SOURCE, **parsed_plain)
    plain_body = _request_body(SOURCE, plain_plan)
    assert plain_body["isAllDay"] is False
    for absent_key in ("description", "location", "reminders", "onlineMeetingInfo"):
        assert absent_key not in plain_body

    # 2. Timed event with all Tier 2 optional fields explicitly provided.
    rich_args = {
        "summary": "架构评审",
        "is_all_day": False,
        "start_at": "2026-12-02T15:00:00+08:00",
        "end_at": "2026-12-02T16:00:00+08:00",
        "location": "A座3楼会议室",
        "description": "讨论V2接口方案\n确认排期",
        "reminder_minutes": 30,
        "online_meeting": True,
    }
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(rich_args)))
    rich = planner.plan_tool("rich", calendar_write_enabled=True, today=date(2026, 12, 1))
    parsed_rich = parse_calendar_request(rich.calendar_request)
    assert parsed_rich["location"] == "A座3楼会议室"
    assert parsed_rich["description"] == "讨论V2接口方案\n确认排期"
    assert parsed_rich["reminder_minutes"] == 30
    assert parsed_rich["online_meeting"] is True
    rich_plan = calendar_write_plan(SOURCE, **parsed_rich)
    rich_body = _request_body(SOURCE, rich_plan)
    assert rich_body["location"] == {"displayName": "A座3楼会议室"}
    assert rich_body["description"] == "讨论V2接口方案\n确认排期"
    assert rich_body["reminders"] == [{"method": "dingtalk", "minutes": 30}]
    assert rich_body["onlineMeetingInfo"] == {"type": "dingtalk"}

    # reminder_minutes=0 (at event start) is distinct from omitted.
    zero_rem = dict(plain_args, reminder_minutes=0)
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(zero_rem)))
    parsed_zero = parse_calendar_request(
        planner.plan_tool("zero rem", calendar_write_enabled=True, today=date(2026, 12, 1)).calendar_request,
    )
    assert parsed_zero["reminder_minutes"] == 0
    assert _request_body(SOURCE, calendar_write_plan(SOURCE, **parsed_zero))["reminders"] == [
        {"method": "dingtalk", "minutes": 0},
    ]

    # 3. All-day single-day and multi-day events convert inclusive end_date to DingTalk's exclusive T+1.
    for start_d, end_d, expected_excl in (
        ("2026-12-03", "2026-12-03", date(2026, 12, 4)),
        ("2026-12-03", "2026-12-05", date(2026, 12, 6)),
    ):
        all_day_args = {"summary": "出差北京", "is_all_day": True, "start_date": start_d, "end_date": end_d}
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(all_day_args)))
        prop = planner.plan_tool("all day", calendar_write_enabled=True, today=date(2026, 12, 1))
        parsed = parse_calendar_request(prop.calendar_request)
        assert parsed == {
            "summary": "出差北京",
            "is_all_day": True,
            "start": date.fromisoformat(start_d),
            "end": expected_excl,
        }
        plan = calendar_write_plan(SOURCE, **parsed)
        body = _request_body(SOURCE, plan)
        assert body == {
            "summary": "出差北京",
            "isAllDay": True,
            "start": {"date": start_d},
            "end": {"date": expected_excl.isoformat()},
        }

    # 4. Negative cases: mismatched timed/all-day, out-of-range reminders, bad types, span > 14d, injected keys.
    for bad in (
        {"summary": "x", "is_all_day": True, "start_date": "2026-12-03", "end_date": "2026-12-03",
         "start_at": "2026-12-03T10:00:00+08:00"},
        {"summary": "x", "is_all_day": False, "start_at": "2026-12-03T10:00:00+08:00",
         "end_at": "2026-12-03T11:00:00+08:00", "start_date": "2026-12-03"},
        {"summary": "x", "is_all_day": True, "start_date": "2026-12-01", "end_date": "2026-12-15"},
        {"summary": "x", "is_all_day": True, "start_date": "2026-12-05", "end_date": "2026-12-04"},
        plain_args | {"reminder_minutes": -1},
        plain_args | {"reminder_minutes": 40321},
        plain_args | {"reminder_minutes": True},
        plain_args | {"online_meeting": "yes"},
        plain_args | {"location": "line1\nline2"},
        plain_args | {"attendees": ["other"]},
        plain_args | {"actor": "other"},
    ):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(bad)))
        with pytest.raises(PlanningFailed):
            planner.plan_tool("bad tier2", calendar_write_enabled=True, today=date(2026, 12, 1))


def test_calendar_view_excludes_non_overlapping_events(monkeypatch):
    rows = [
        event("2026-11-28T07:00:00+08:00", "2026-11-28T09:00:00+08:00", ref="overlap"),
        event("2026-11-30T08:00:00+08:00", "2026-11-30T09:00:00+08:00", ref="at-end"),
        event("2026-11-27", "2026-11-28", all_day=True, ref="before"),
    ]
    monkeypatch.setattr("requests.get", Mock(return_value=response(rows)))
    result = SOURCE.list_events(ACTOR, DATES)
    assert result.status == "partial"
    assert [item.ref for item in result.events] == ["overlap"]


def test_partial_empty_calendar_reply_does_not_imply_free_time():
    from eureka.integrations.dingtalk.calendar import CalendarResult
    from eureka.tasks.calendar_read_reply import format_calendar_reply

    day = date(2026, 11, 28)
    text = format_calendar_reply(CalendarResult("partial"), authorized=True, date_range=(day, day), today=day)
    assert "查询不完整" in text
    assert "无法确认是否空闲" in text
    assert "没有日程" not in text
