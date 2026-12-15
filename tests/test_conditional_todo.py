from datetime import date, datetime

from eureka.agent.planner import CALENDAR_ZONE
from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
from eureka.tasks.conditional_todo import afternoon_status


def test_afternoon_status_projects_free_busy_and_partial():
    day = date(2026, 12, 9)
    assert afternoon_status(CalendarResult("no_match"), day) == "free"
    assert afternoon_status(CalendarResult("partial"), day) == "partial"

    morning = CalendarEvent(
        "e1",
        datetime(2026, 12, 9, 9, 0, tzinfo=CALENDAR_ZONE),
        datetime(2026, 12, 9, 10, 0, tzinfo=CALENDAR_ZONE),
        "晨会",
    )
    assert afternoon_status(CalendarResult("ok", (morning,)), day) == "free"

    afternoon = CalendarEvent(
        "e2",
        datetime(2026, 12, 9, 14, 0, tzinfo=CALENDAR_ZONE),
        datetime(2026, 12, 9, 15, 0, tzinfo=CALENDAR_ZONE),
        "评审会",
    )
    assert afternoon_status(CalendarResult("ok", (afternoon,)), day) == "busy"
