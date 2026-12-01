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
    resolve.assert_called_once_with(None, ACTOR, oauth.cipher, "fixture-app", "fixture-secret", admitted=True)
    http.assert_called_once()


def test_planner_supports_bounded_calendar_date_range_and_rejects_injection(monkeypatch):
    import json

    from eureka.agent.planner import CALENDAR_RANGE_FUNCTION, ChatPlanner, PlanningFailed, ToolProposal
    from eureka.tools.gateway import CALENDAR_RANGE_TOOL

    def mock_reply(arguments, *, name=CALENDAR_RANGE_FUNCTION):
        return Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"tool_calls": [{
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }]},
            }],
        })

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

    def fake_pilot(_conn, _oauth, principal, dates, *, pilot_actor):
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
