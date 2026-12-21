"""Unit tests for ported DingTalk video meeting list & verified join-link tools."""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
from eureka.tasks.calendar_read_reply import format_calendar_reply
from eureka.tools.registry import resolve_admitted_tool, tool_spec
from eureka.tools.video_meetings import (
    VIDEO_JOIN,
    VIDEO_JOIN_ID,
    VIDEO_LIST,
    VIDEO_LIST_ID,
    format_join_info,
    join_information,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_video_meeting_tools_registered_and_parse_strictly():
    assert resolve_admitted_tool(VIDEO_LIST.name, VIDEO_LIST) is VIDEO_LIST
    assert resolve_admitted_tool(VIDEO_JOIN.name, VIDEO_JOIN) is VIDEO_JOIN
    assert tool_spec(VIDEO_LIST).domain == "calendar"
    assert tool_spec(VIDEO_JOIN).domain == "calendar"

    p_list = VIDEO_LIST.parse_arguments({"start_date": "2026-12-21", "end_date": "2026-12-21"})
    assert p_list.tool_id == VIDEO_LIST_ID and p_list.start_date == date(2026, 12, 21)

    p_join = VIDEO_JOIN.parse_arguments({"position": 2})
    assert p_join.tool_id == VIDEO_JOIN_ID and p_join.video_meeting_position == 2

    for bad in ({}, {"position": 0}, {"position": 11}, {"position": "1"}, {"position": 1, "event_id": "raw"}):
        with pytest.raises(ValueError):
            VIDEO_JOIN.parse_arguments(bad)


def test_join_information_validates_https_and_bound_native_urls_only():
    assert join_information({"summary": "https://meeting.dingtalk.com/j/fake"}) is None
    assert join_information({"onlineMeetingInfo": {"type": "zoom", "url": "https://zoom.us/j/1"}}) is None

    https_info = join_information({
        "onlineMeetingInfo": {
            "type": "dingtalk",
            "conferenceId": "conf_123",
            "url": "https://meeting.dingtalk.com/j/abc_123",
        },
    })
    assert https_info == {"conference_id": "conf_123", "url": "https://meeting.dingtalk.com/j/abc_123"}

    native_ok = join_information({
        "onlineMeetingInfo": {
            "type": "dingtalk",
            "conferenceId": "conf_123",
            "url": "dingtalk://dingtalkclient/page/videoConfFromCalendar?confId=conf_123&appendCalendarId=1&calendarId=998877",
        },
    })
    assert native_ok["url"].startswith("dingtalk://dingtalkclient/page/videoConfFromCalendar?confId=conf_123")

    # Mismatched confId or arbitrary URL must be stripped
    native_mismatch = join_information({
        "onlineMeetingInfo": {
            "type": "dingtalk",
            "conferenceId": "conf_123",
            "url": "dingtalk://dingtalkclient/page/videoConfFromCalendar?confId=other_999&appendCalendarId=1&calendarId=998877",
        },
    })
    assert native_mismatch == {"conference_id": "conf_123", "url": ""}

    evil_url = join_information({
        "onlineMeetingInfo": {
            "type": "dingtalk",
            "conferenceId": "conf_123",
            "url": "https://evil.example/phish",
        },
    })
    assert evil_url == {"conference_id": "conf_123", "url": ""}


def test_format_video_meeting_list_and_join_info():
    day = date(2026, 12, 21)
    ev = CalendarEvent(
        "ev-1",
        datetime(2026, 12, 21, 14, 0, tzinfo=SHANGHAI),
        datetime(2026, 12, 21, 15, 0, tzinfo=SHANGHAI),
        "青柠灰度评审",
        video_meeting=True,
    )
    list_text = format_calendar_reply(
        CalendarResult("ok", (ev,), video_only=True),
        authorized=True, date_range=(day, day), today=day,
    )
    assert "标记为钉钉视频会议的日程" in list_text
    assert "〔1〕12-21 14:00 青柠灰度评审" in list_text
    assert "第一场视频会议的入会信息" in list_text

    join_text = format_join_info({
        "status": "ok",
        "title": "青柠灰度评审",
        "time": "2026-12-21 14:00–15:00",
        "join": {"conference_id": "conf_123", "url": "https://meeting.dingtalk.com/j/abc_123"},
    })
    assert "会议 ID：conf_123" in join_text
    assert "入会链接：https://meeting.dingtalk.com/j/abc_123" in join_text


def test_read_video_meeting_join_info_via_gateway(monkeypatch):
    from eureka.tools import gateway_calendar

    lease = SimpleNamespace(tenant="T", installation="I", task_id=uuid4(), actor="A")
    oauth = SimpleNamespace(
        binding=SimpleNamespace(tenant_id="T", installation_id="I"),
        cipher=object(), client_id="cid", client_secret="sec",
    )
    body = {
        "id": "ev-1",
        "summary": "青柠灰度评审",
        "isAllDay": False,
        "status": "confirmed",
        "start": {"dateTime": "2026-12-21T14:00:00+08:00"},
        "end": {"dateTime": "2026-12-21T15:00:00+08:00"},
        "onlineMeetingInfo": {
            "type": "dingtalk",
            "conferenceId": "conf_123",
            "url": "dingtalk://dingtalkclient/page/videoConfFromCalendar?confId=conf_123&appendCalendarId=0&calendarId=12345",
        },
    }
    expected_ref = uuid4()
    monkeypatch.setattr(gateway_calendar, "gateway_dep", lambda name, default: {
        "profile_subject": lambda *a: "A",
        "resolve_own_calendar": lambda *a, **kw: SimpleNamespace(credential_ref=expected_ref),
        "fetch_calendar_event_detail": lambda source, ref: body if ref == "ev-1" else None,
    }.get(name, default))

    detail = gateway_calendar.read_video_meeting_join_info(
        MagicMock(), oauth, lease, "ev-1", pilot_actor="A", expected_ref=expected_ref,
    )
    assert detail["status"] == "ok"
    assert detail["title"] == "青柠灰度评审"
    assert detail["join"]["conference_id"] == "conf_123"
    assert "videoConfFromCalendar" in detail["join"]["url"]


def test_third_party_meeting_links_and_calendar_update_online_meeting():
    from eureka.tools.calendar_tools import CALENDAR_MANAGE

    # Tencent Meeting link in location or description is extracted and formatted cleanly
    tm = join_information({
        "summary": "跨公司评审",
        "location": {"displayName": "https://meeting.tencent.com/dm/abcDEF123456"},
    })
    assert tm == {
        "provider": "腾讯会议",
        "conference_id": "",
        "url": "https://meeting.tencent.com/dm/abcDEF123456",
        "source": "calendar_field",
    }
    text = format_join_info({"status": "ok", "title": "跨公司评审", "time": "2026-12-21 19:00–19:30", "join": tm})
    assert "腾讯会议" in text and "https://meeting.tencent.com/dm/abcDEF123456" in text and "来源：日程地点/备注" in text

    # Arbitrary non-allowlisted URLs in location/description are never extracted
    assert join_information({"location": {"displayName": "https://evil.example/meet/123"}}) is None

    # manage_my_calendar_events supports converting an existing event to DingTalk video meeting
    p_dt = CALENDAR_MANAGE.parse_arguments({
        "action": "update",
        "target_start_date": "2026-12-21",
        "target_end_date": "2026-12-21",
        "target_summary": "Eureka换卡验收",
        "new_online_meeting": True,
    })
    assert p_dt.calendar_modify["new_online_meeting"] is True

    # And supports adding a Tencent Meeting link via new_location
    p_tm = CALENDAR_MANAGE.parse_arguments({
        "action": "update",
        "target_start_date": "2026-12-21",
        "target_end_date": "2026-12-21",
        "target_summary": "Eureka换卡验收",
        "new_location": "https://meeting.tencent.com/dm/abcDEF123456",
    })
    assert p_tm.calendar_modify["new_location"] == "https://meeting.tencent.com/dm/abcDEF123456"
