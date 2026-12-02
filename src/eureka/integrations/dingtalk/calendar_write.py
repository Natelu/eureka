"""Candidate write adapter for a single private calendar event (timed or all-day)."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import quote

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import _event
from eureka.integrations.dingtalk.reply import ORIGIN
from eureka.tasks.leases import _require_owner, finish_with_reply
from eureka.tasks.write_operations import (
    WritePlan, WriteReadback, record_write_readback, record_write_receipt, reserve_write, write_receipt_for_readback,
)

TOOL = "calendar.create"
PROVIDER = "dingtalk-open-api"
MAX_REMINDER_MINUTES = 40320
MAX_ALL_DAY_SPAN = 14


def _segment(value):
    if not isinstance(value, str) or not value.strip() or value in (".", "..") or len(value) > 512:
        raise ValueError("invalid calendar identifier")
    return quote(value, safe="")


def _resource(source):
    user = _segment(source.calendar_user_id)
    calendar = _segment(source.primary_calendar_id)
    return f"/v1.0/calendar/users/{user}/calendars/{calendar}/events"


def _validate_optional(*, description=None, location=None, reminder_minutes=None, online_meeting=False):
    extra = {}
    if description is not None:
        if (not isinstance(description, str) or not 1 <= len(description) <= 1000
                or not description.strip() or not all(ch.isprintable() or ch == "\n" for ch in description)):
            raise ValueError("invalid calendar description")
        extra["description"] = description.strip()
    if location is not None:
        if (not isinstance(location, str) or not 1 <= len(location) <= 120
                or location.strip() != location or not all(ch.isprintable() for ch in location)):
            raise ValueError("invalid calendar location")
        extra["location"] = location
    if reminder_minutes is not None:
        if type(reminder_minutes) is not int or not 0 <= reminder_minutes <= MAX_REMINDER_MINUTES:
            raise ValueError("invalid calendar reminder minutes")
        extra["reminder_minutes"] = reminder_minutes
    if type(online_meeting) is not bool:
        raise ValueError("invalid online meeting flag")
    if online_meeting:
        extra["online_meeting"] = True
    return extra


def calendar_write_plan(source, *, summary, start, end, time_zone=None, is_all_day=False,
                        description=None, location=None, reminder_minutes=None, online_meeting=False):
    if not isinstance(summary, str) or not summary.strip() or type(is_all_day) is not bool:
        raise ValueError("invalid calendar event")
    extra = _validate_optional(
        description=description, location=location,
        reminder_minutes=reminder_minutes, online_meeting=online_meeting,
    )
    if is_all_day:
        if (type(start) is not date or type(end) is not date or time_zone is not None
                or start >= end or (end - start) > timedelta(days=MAX_ALL_DAY_SPAN)):
            raise ValueError("invalid all-day calendar event")
        return WritePlan(TOOL, PROVIDER, _resource(source), {
            "summary": summary, "is_all_day": True,
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            **extra,
        })
    if (not isinstance(time_zone, str)
            or not isinstance(start, datetime) or not isinstance(end, datetime) or start.utcoffset() is None
            or end.utcoffset() is None or start.astimezone(timezone.utc) >= end.astimezone(timezone.utc)):
        raise ValueError("invalid timed calendar event")
    zone = ZoneInfo(time_zone)
    return WritePlan(TOOL, PROVIDER, _resource(source), {
        "summary": summary, "start": start.astimezone(timezone.utc).isoformat(),
        "end": end.astimezone(timezone.utc).isoformat(), "time_zone": zone.key,
        **extra,
    })


def _request_body(source, plan):
    args = plan.arguments
    is_all_day = bool(args.get("is_all_day", False))
    optional = {
        "description": args.get("description"),
        "location": args.get("location"),
        "reminder_minutes": args.get("reminder_minutes"),
        "online_meeting": bool(args.get("online_meeting", False)),
    }
    if is_all_day:
        start_day = date.fromisoformat(args["start_date"])
        end_day = date.fromisoformat(args["end_date"])
        canonical = calendar_write_plan(
            source, summary=args["summary"], start=start_day, end=end_day, is_all_day=True, **optional,
        )
        if canonical != plan:
            raise ValueError("expected the exact confirmed calendar plan")
        body = {
            "summary": args["summary"], "isAllDay": True,
            "start": {"date": start_day.isoformat()},
            "end": {"date": end_day.isoformat()},
        }
    else:
        start, end = (datetime.fromisoformat(args[key]) for key in ("start", "end"))
        canonical = calendar_write_plan(
            source, summary=args["summary"], start=start, end=end, time_zone=args["time_zone"], **optional,
        )
        if canonical != plan:
            raise ValueError("expected the exact confirmed calendar plan")
        zone = ZoneInfo(args["time_zone"])
        body = {
            "summary": args["summary"], "isAllDay": False,
            "start": {"dateTime": start.astimezone(zone).isoformat(), "timeZone": zone.key},
            "end": {"dateTime": end.astimezone(zone).isoformat(), "timeZone": zone.key},
        }
    if "description" in args:
        body["description"] = args["description"]
    if "location" in args:
        body["location"] = {"displayName": args["location"]}
    if "reminder_minutes" in args:
        body["reminders"] = [{"method": "dingtalk", "minutes": args["reminder_minutes"]}]
    if args.get("online_meeting") is True:
        body["onlineMeetingInfo"] = {"type": "dingtalk"}
    return body


def _matches_task(conn, lease, source):
    actor, _, kind, _ = _require_owner(conn, lease)
    return (kind == "private" and source.principal == Principal(lease.tenant, lease.installation, actor)
            and source.grant_is_current() is True)


def _provider_json(method, source, path, **kwargs):
    try:
        response = method(ORIGIN + path, headers={"x-acs-dingtalk-access-token": source.access_token},
                          timeout=(3, 8), allow_redirects=False, **kwargs)
        if response.status_code == 200:
            return response.json()
    except (requests.RequestException, ValueError):
        pass
    return None


def submit_calendar_write(conn, lease, source, plan):
    """Return the operation ID after recording acceptance or uncertainty; never retry POST."""
    body = _request_body(source, plan)
    with conn.transaction():
        if not _matches_task(conn, lease, source):
            return None
    operation_id = reserve_write(conn, lease, plan)
    if operation_id is None:
        return None
    receipt = None
    if source.grant_is_current() is True:
        result = _provider_json(requests.post, source, plan.resource, json=body)
        if isinstance(result, dict):
            try:
                _segment(result.get("id"))
                receipt = result["id"]
            except ValueError:
                pass
    with conn.transaction():
        if not record_write_receipt(conn, lease, operation_id, receipt):
            return None
    return operation_id


def verify_calendar_write(conn, lease, source, plan, operation_id):
    """Read the provider resource and compare only values actually observed in the response."""
    _request_body(source, plan)
    with conn.transaction():
        if not _matches_task(conn, lease, source):
            return False
        receipt = write_receipt_for_readback(conn, lease, plan, operation_id)
    if receipt is None:
        return False
    if source.grant_is_current() is not True:
        return False
    expected_all_day = bool(plan.arguments.get("is_all_day", False))
    body = _provider_json(requests.get, source, plan.resource + "/" + _segment(receipt))
    if not isinstance(body, dict) or body.get("id") != receipt or body.get("isAllDay") is not expected_all_day:
        return False
    attendees = body.get("attendees")
    if (not isinstance(attendees, list) or any(not isinstance(a, dict) or a.get("self") is not True
                                               for a in attendees)
            or body.get("recurrence") or body.get("seriesMasterId")
            or body.get("status") == "cancelled"):
        return False
    observed_optional = {}
    if "description" in plan.arguments:
        observed_optional["description"] = body.get("description")
    if "location" in plan.arguments:
        loc = body.get("location")
        observed_optional["location"] = loc.get("displayName") if isinstance(loc, dict) else None
    if "reminder_minutes" in plan.arguments:
        reminders = body.get("reminders")
        expected_minutes = plan.arguments["reminder_minutes"]
        matched = None
        if isinstance(reminders, list):
            for item in reminders:
                if not isinstance(item, dict) or item.get("method") != "dingtalk":
                    continue
                raw_min = item.get("minutes")
                if raw_min == expected_minutes or (isinstance(raw_min, str) and raw_min == str(expected_minutes)):
                    matched = expected_minutes
                    break
        observed_optional["reminder_minutes"] = matched
    if plan.arguments.get("online_meeting") is True:
        meeting = body.get("onlineMeetingInfo")
        observed_optional["online_meeting"] = isinstance(meeting, dict) and meeting.get("type") == "dingtalk"
    try:
        actual = _event(body)
        if expected_all_day:
            observed = calendar_write_plan(
                source, summary=actual.summary, start=actual.start, end=actual.end,
                is_all_day=True, **observed_optional,
            )
        else:
            zone = body["start"]["timeZone"]
            if body["end"]["timeZone"] != zone:
                return False
            observed = calendar_write_plan(
                source, summary=actual.summary, start=actual.start, end=actual.end,
                time_zone=zone, **observed_optional,
            )
    except (ValueError, TypeError, KeyError, OverflowError, ZoneInfoNotFoundError):
        return False
    with conn.transaction():
        if not _matches_task(conn, lease, source) or not record_write_readback(
            conn, lease, plan, operation_id, WriteReadback(actual.ref, observed),
        ):
            return False
        finish_with_reply(conn, lease, template="calendar_verified_v1")
        return True
