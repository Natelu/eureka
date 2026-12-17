from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eureka.agent.planner import CALENDAR_ZONE
from eureka.agent.skills import skill_guidance
from eureka.integrations.dingtalk.calendar import CalendarEvent
from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
from eureka.tasks.agent_todo import filter_todos
from eureka.tasks.office_queries import neighbors, open_slots
from eureka.tools import registry as r
from eureka.tools.gateway_messages import GroupMessagesOutcome
from eureka.tools.todo_tools import FILTERED_TODOS, filtered_todo_request

NOW = datetime(2026, 12, 17, 9, tzinfo=CALENDAR_ZONE)


def test_scene_contracts_do_not_expand_current_permissions():
    assert {spec.scene for spec in r.REGISTRY.values()} == {
        "people", "groups", "messages", "documents", "calendar", "todos", "evidence", "video_meetings",
    }
    step = r.snapshot("initial", (r.MESSAGE_SEARCH, r.DOCUMENT_SEARCH, r.CALENDAR_UPDATE),
                      scenes=frozenset({"messages"}))
    assert step.tools == (r.MESSAGE_SEARCH,)
    assert skill_guidance("group-message-review", step.read_ids)
    assert not skill_guidance("group-message-review", set())
    assert not skill_guidance("../unknown", step.read_ids)
    for tool in (r.CALENDAR_DETAIL, r.MESSAGE_CONTEXT, r.VIDEO_LIST, r.VIDEO_JOIN):
        with pytest.raises(ValueError):
            r.snapshot("initial", (tool,))
        with pytest.raises(ValueError):
            tool.parse_arguments({"position": 1, "uid": "another"})


def test_deadlines_preserve_partial_coverage_and_boundary():
    assert filtered_todo_request("今天有哪些待办到期？")["due"] == "today"
    assert filtered_todo_request("哪些待办已经逾期了")["due"] == "overdue"
    args = filtered_todo_request("查询逾期的高优先级待办")
    proposal = FILTERED_TODOS.parse_arguments(args)
    due = int(NOW.timestamp() * 1000)
    items = tuple(TodoItem(str(i), "任务", False, d, p)
                  for i, (d, p) in enumerate([(due, 40), (due-1, 20), (None, 30), (due-1, 30)]))
    result, label = filter_todos(TodoListResult("partial", items), proposal, NOW)
    assert result.status == "partial" and result.items == items[-1:] and "逾期" in label
    assert not filtered_todo_request("帮我创建一个今天到期的待办")
    assert not filtered_todo_request("如果有空就查今天到期的待办")


def test_availability_merges_overlap_and_handles_all_day():
    def event(start, end):
        return CalendarEvent("a", start, end, "会议")
    end = NOW + timedelta(hours=4)
    assert not open_slots([event(NOW.date(), end.date() + timedelta(days=1))], NOW, end, 30)
    busy = [event(NOW, NOW + timedelta(hours=2)), event(NOW + timedelta(hours=1), end - timedelta(hours=1))]
    assert open_slots(busy, NOW, end, 60) == [(end - timedelta(hours=1), end)]


def test_neighbors_reject_unverifiable_order_and_missing_reference():
    row = SimpleNamespace(resource_ref="A", occurred_at=NOW)
    other = SimpleNamespace(resource_ref="B", occurred_at=NOW)
    result = GroupMessagesOutcome("partial", messages=(row, other))
    assert neighbors(result, "A").status == neighbors(result, "C").status == "unavailable"


def test_calendar_detail_rejects_replaced_credential(monkeypatch):
    from eureka.tools import gateway_calendar as gw
    from unittest.mock import MagicMock

    monkeypatch.setattr(gw, "profile_subject", lambda *_: "A")
    monkeypatch.setattr(gw, "resolve_own_calendar", lambda *a, **kw: SimpleNamespace(credential_ref="new"))
    fetch = Mock()
    monkeypatch.setattr(gw, "fetch_calendar_event_detail", fetch)
    oauth = SimpleNamespace(binding=SimpleNamespace(tenant_id="T", installation_id="I"),
                            cipher=None, client_id=None, client_secret=None)
    result = gw.read_event_detail(MagicMock(), oauth, SimpleNamespace(tenant="T", installation="I"),
                                  "event", pilot_actor="A", expected_ref="old")
    assert result["status"] == "unavailable"
    fetch.assert_not_called()


def test_video_queries_and_link_boundaries():
    from eureka.integrations.dingtalk.calendar import _event
    from eureka.tasks.video_meetings import video_dates, format_join
    from eureka.tools.video_meetings import join_information

    assert video_dates("帮我查下周的线上会议", NOW.date())[0].weekday() == 0
    assert video_dates("帮我预约明天的视频会议", NOW.date()) is None
    assert video_dates("取消今天的视频会议", NOW.date()) is None
    info = {"type": "dingtalk", "conferenceId": "123", "url": "https://meeting.dingtalk.com/j/fixture"}
    data = {"onlineMeetingInfo": info, "summary": "示例", "id": "v1", "isAllDay": True,
            "start": {"date": "2026-12-17"}, "end": {"date": "2026-12-18"}}
    assert _event(data).video_meeting
    assert info["url"] in format_join({"time": "09:00", "join": join_information(data)})
    assert join_information({"description": info["url"]}) is None
    for url in ("https://meeting.dingtalk.com.evil.invalid/j/test", "https://meeting.dingtalk.com/j/a?next=x",
                "http://meeting.dingtalk.com/j/test", "https://meeting.dingtalk.com/j/a\ntext"):
        info.update(url=url, conferenceId="bad\ntext")
        assert join_information(data) == {"url": "", "conference_id": ""}


def test_video_gateway_projects_links_only_on_explicit_request(monkeypatch):
    from unittest.mock import MagicMock
    from eureka.tools import gateway_calendar as gw

    monkeypatch.setattr(gw, "profile_subject", lambda *_: "A")
    monkeypatch.setattr(gw, "resolve_own_calendar", lambda *a, **kw: SimpleNamespace(credential_ref="current"))
    body = {"id": "v1", "summary": "示例", "isAllDay": True,
            "start": {"date": "2026-12-17"}, "end": {"date": "2026-12-18"},
            "onlineMeetingInfo": {"type": "dingtalk", "conferenceId": "123",
                                  "url": "https://meeting.dingtalk.com/j/fixture"}}
    fetch = Mock(return_value=body)
    monkeypatch.setattr(gw, "fetch_calendar_event_detail", fetch)
    oauth = SimpleNamespace(binding=SimpleNamespace(tenant_id="T", installation_id="I"),
                            cipher=None, client_id=None, client_secret=None)
    args = MagicMock(), oauth, SimpleNamespace(tenant="T", installation="I"), "v1"
    kwargs = dict(pilot_actor="A", expected_ref="current")
    assert gw.read_event_detail(*args, pilot_actor="B", expected_ref="current", include_join=True)["status"] == "denied"
    fetch.assert_not_called()
    assert "join" not in gw.read_event_detail(*args, **kwargs)
    assert gw.read_event_detail(*args, **kwargs, include_join=True)["join"]["url"] == body["onlineMeetingInfo"]["url"]
    body["status"] = "cancelled"
    assert gw.read_event_detail(*args, **kwargs, include_join=True)["status"] == "unavailable"


def test_native_calendar_join_requires_exact_action_and_conference():
    from eureka.tools.video_meetings import join_information

    link = ("dingtalk://dingtalkclient/page/videoConfFromCalendar?confId=fixture-1"
            "&appendCalendarId=1&calendarId=123")
    info = {"type": "dingtalk", "conferenceId": "fixture-1", "url": link}
    assert join_information({"onlineMeetingInfo": info})["url"] == link
    for bad in (link.replace("fixture-1", "other"), link.replace("videoConfFromCalendar", "other"),
                link + "&confId=other", link + "#redirect", link + "%26", link + "\n",
                link.replace("dingtalkclient/", "dingtalkclient.invalid/")):
        info["url"] = bad
        assert not join_information({"onlineMeetingInfo": info})["url"]
