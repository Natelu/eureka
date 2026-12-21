"""Candidate adapter for a verified employee's own main calendar view."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from uuid import UUID
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.reply import ORIGIN
from eureka.workplace.query import DateRange

PAGE_SIZE = 20


@dataclass(frozen=True)
class CalendarEvent:
    ref: str
    start: datetime | date
    end: datetime | date
    summary: str = field(repr=False)
    video_meeting: bool = field(default=False, compare=False, repr=False)


@dataclass(frozen=True)
class CalendarResult:
    status: Literal["ok", "no_match", "denied", "unavailable", "partial"]
    events: tuple[CalendarEvent, ...] = field(default=(), repr=False)
    video_only: bool = False


@dataclass(frozen=True)
class OwnCalendarSource:
    """IDs and the delegated token must be supplied by a trusted, verified binding."""

    principal: Principal
    calendar_user_id: str = field(repr=False)
    primary_calendar_id: str = field(repr=False)
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)

    def list_events(self, actor: Principal, dates: DateRange, *, page_budget=3) -> CalendarResult:
        if actor != self.principal:
            return CalendarResult("denied")
        if (type(page_budget) is not int or not 1 <= page_budget <= 10
                or dates.start_utc.utcoffset() != timedelta(0) or dates.end_utc.utcoffset() != timedelta(0)
                or dates.start_utc >= dates.end_utc):
            raise ValueError("expected a bounded UTC calendar query")
        if not all(isinstance(value, str) and value.strip() and value not in (".", "..")
                   for value in (*actor.scope, self.calendar_user_id, self.primary_calendar_id, self.access_token)):
            return CalendarResult("denied")

        user, calendar = (quote(value, safe="") for value in (self.calendar_user_id, self.primary_calendar_id))
        url = f"{ORIGIN}/v1.0/calendar/users/{user}/calendars/{calendar}/eventsview"
        params = {"timeMin": dates.start_utc.isoformat(), "timeMax": dates.end_utc.isoformat(), "maxResults": PAGE_SIZE}
        zone = ZoneInfo(dates.timezone)
        outside_range = False
        events = {}
        seen = set()
        complete = False
        for _ in range(page_budget):
            if self.grant_is_current() is not True:
                return CalendarResult("denied")
            page = _fetch(url, params, self.access_token)
            if page is False:
                return CalendarResult("denied")
            if page is None:
                break
            entries, cursor = page
            for event in entries:
                start, end = event.start, event.end
                if not isinstance(start, datetime):
                    start = datetime.combine(start, time.min, zone)
                    end = datetime.combine(end, time.min, zone)
                if end <= dates.start_utc or start >= dates.end_utc:
                    outside_range = True
                    continue
                identity = (event.ref, event.start)
                if identity in events and events[identity] != event:
                    return CalendarResult("unavailable")
                events[identity] = event
            if not cursor:
                complete = True
                break
            if cursor in seen:
                break
            seen.add(cursor)
            params = params | {"nextToken": cursor}

        if self.grant_is_current() is not True:
            return CalendarResult("denied")
        if outside_range:
            return CalendarResult("partial", tuple(events.values()))
        if complete:
            return CalendarResult("ok" if events else "no_match", tuple(events.values()))
        return CalendarResult("partial" if events or seen else "unavailable", tuple(events.values()))


def _fetch(url, params, token):
    try:
        response = requests.get(url, params=params, headers={"x-acs-dingtalk-access-token": token},
                                allow_redirects=False, timeout=(3, 8))
        if response.status_code in (401, 403):
            return False
        if response.status_code != 200:
            return None
        body = response.json()
        if not isinstance(body, dict):
            return None
        if "events" in body:
            raw_events = body["events"]
            if not isinstance(raw_events, list):
                return None
        elif (body.keys() <= {"requestId", "nextToken"}
              and isinstance(body.get("requestId"), str) and body["requestId"].strip()):
            # Empty pages may omit events. A request ID alone cannot validate a different payload shape.
            raw_events = []
        else:
            return None
        cursor = body.get("nextToken")
        if (cursor not in (None, "") and (not isinstance(cursor, str) or not cursor.strip())
                or len(raw_events) > PAGE_SIZE):
            return None
        # eventsview also returns cancelled instances of recurring events.
        # Exclude them before numbering meetings or computing busy intervals.
        if any(not isinstance(item, dict) for item in raw_events):
            return None
        return tuple(_event(item) for item in raw_events if item.get("status") != "cancelled"), cursor
    except (requests.RequestException, ValueError, TypeError, KeyError, OverflowError):
        return None


def _event(item):
    ref, summary, all_day = item["id"], item["summary"], item["isAllDay"]
    if not isinstance(ref, str) or not ref.strip() or not isinstance(summary, str) or type(all_day) is not bool:
        raise ValueError("invalid event")
    start, end = (_time(item[boundary], all_day) for boundary in ("start", "end"))
    if start >= end:
        raise ValueError("invalid event range")
    from eureka.tools.video_meetings import third_party_meeting_info

    info = item.get("onlineMeetingInfo")
    video = (isinstance(info, dict) and info.get("type") == "dingtalk") or third_party_meeting_info(item) is not None
    return CalendarEvent(ref, start, end, summary, video_meeting=video)


def _time(value, all_day):
    if all_day:
        return date.fromisoformat(value["date"])
    instant = datetime.fromisoformat(value["dateTime"])
    if instant.utcoffset() is None:
        raise ValueError("missing event offset")
    return instant.astimezone(timezone.utc)
