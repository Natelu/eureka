"""Candidate write adapter for a single timed private calendar event."""
from datetime import datetime, timezone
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


def _segment(value):
    if not isinstance(value, str) or not value.strip() or value in (".", "..") or len(value) > 512:
        raise ValueError("invalid calendar identifier")
    return quote(value, safe="")


def _resource(source):
    user = _segment(source.calendar_user_id)
    calendar = _segment(source.primary_calendar_id)
    return f"/v1.0/calendar/users/{user}/calendars/{calendar}/events"


def calendar_write_plan(source, *, summary, start, end, time_zone):
    if (not isinstance(summary, str) or not summary.strip() or not isinstance(time_zone, str)
            or not isinstance(start, datetime) or not isinstance(end, datetime) or start.utcoffset() is None
            or end.utcoffset() is None or start.astimezone(timezone.utc) >= end.astimezone(timezone.utc)):
        raise ValueError("invalid timed calendar event")
    zone = ZoneInfo(time_zone)
    return WritePlan(TOOL, PROVIDER, _resource(source), {
        "summary": summary, "start": start.astimezone(timezone.utc).isoformat(),
        "end": end.astimezone(timezone.utc).isoformat(), "time_zone": zone.key,
    })


def _request_body(source, plan):
    args = plan.arguments
    start, end = (datetime.fromisoformat(args[key]) for key in ("start", "end"))
    canonical = calendar_write_plan(source, summary=args["summary"], start=start, end=end, time_zone=args["time_zone"])
    if canonical != plan:
        raise ValueError("expected the exact confirmed calendar plan")
    zone = ZoneInfo(args["time_zone"])
    return {"summary": args["summary"], "isAllDay": False,
            "start": {"dateTime": start.astimezone(zone).isoformat(), "timeZone": zone.key},
            "end": {"dateTime": end.astimezone(zone).isoformat(), "timeZone": zone.key}}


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
    body = _provider_json(requests.get, source, plan.resource + "/" + _segment(receipt))
    if not isinstance(body, dict) or body.get("id") != receipt or body.get("isAllDay") is not False:
        return False
    attendees = body.get("attendees")
    if (not isinstance(attendees, list) or any(not isinstance(a, dict) or a.get("self") is not True
                                               for a in attendees)
            or body.get("recurrence") or body.get("seriesMasterId")
            or body.get("status") == "cancelled"):
        return False
    try:
        actual = _event(body)
        zone = body["start"]["timeZone"]
        if body["end"]["timeZone"] != zone:
            return False
        observed = calendar_write_plan(source, summary=actual.summary, start=actual.start, end=actual.end, time_zone=zone)
    except (ValueError, TypeError, KeyError, OverflowError, ZoneInfoNotFoundError):
        return False
    with conn.transaction():
        if not _matches_task(conn, lease, source) or not record_write_readback(
            conn, lease, plan, operation_id, WriteReadback(actual.ref, observed),
        ):
            return False
        finish_with_reply(conn, lease, template="calendar_verified_v1")
        return True
