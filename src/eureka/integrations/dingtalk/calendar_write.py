"""Candidate write adapter for a single private calendar event (timed or all-day)."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import quote

import requests

from eureka.ops.collector import verified_write
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import _event
from eureka.integrations.dingtalk.reply import ORIGIN
from eureka.tasks.calendar_request import parse_meeting_guard, parse_participant_guard
from eureka.tasks.leases import _require_owner, finish_with_reply
from eureka.tasks.write_operations import (
    WritePlan, WriteReadback, record_write_readback, record_write_receipt, reserve_write, write_receipt_for_readback,
)

TOOL = "calendar.create"
CREATE_TOOL = TOOL
UPDATE_TOOL = "calendar.update"
DELETE_TOOL = "calendar.delete"
ADD_ATTENDEES_TOOL = "calendar.add_attendees"
REMOVE_ATTENDEES_TOOL = "calendar.remove_attendees"
PARTICIPANT_TOOLS = (ADD_ATTENDEES_TOOL, REMOVE_ATTENDEES_TOOL)
CALENDAR_TOOLS = (CREATE_TOOL, UPDATE_TOOL, DELETE_TOOL, *PARTICIPANT_TOOLS)
PROVIDER = "dingtalk-open-api"
MAX_REMINDER_MINUTES = 40320
MAX_ALL_DAY_SPAN = 14
MAX_ATTENDEES = 10
# The event-detail GET documents maxAttendees as [0, 500]. This is separate from
# MAX_EVENT_ATTENDEES, which validates the larger count stored in a meeting guard.
CALENDAR_DETAIL_ATTENDEE_LIMIT = 500


def _segment(value):
    if not isinstance(value, str) or not value.strip() or value in (".", "..") or len(value) > 512:
        raise ValueError("invalid calendar identifier")
    return quote(value, safe="")


def _resource(source):
    user = _segment(source.calendar_user_id)
    calendar = _segment(source.primary_calendar_id)
    return f"/v1.0/calendar/users/{user}/calendars/{calendar}/events"


def _event_resource(source, event_id):
    return f"{_resource(source)}/{_segment(event_id)}"


def _validate_optional(*, description=None, location=None, reminder_minutes=None, online_meeting=False,
                       attendees=None):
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
    if attendees is not None:
        if not isinstance(attendees, (list, tuple)) or not 1 <= len(attendees) <= MAX_ATTENDEES:
            raise ValueError("invalid calendar attendees")
        seen: set[str] = set()
        normalized: list[dict] = []
        for item in attendees:
            if not isinstance(item, dict) or not set(item.keys()).issubset({"union_id", "name", "hint"}):
                raise ValueError("invalid calendar attendee")
            uid = item.get("union_id")
            _segment(uid)
            if any(ch.isspace() for ch in uid):
                raise ValueError("invalid calendar attendee union_id")
            name = item.get("name")
            if (not isinstance(name, str) or not 1 <= len(name) <= 60
                    or name.strip() != name or not all(ch.isprintable() for ch in name)):
                raise ValueError("invalid calendar attendee name")
            if uid in seen:
                continue
            seen.add(uid)
            entry = {"union_id": uid, "name": name}
            if item.get("hint") not in (None, ""):
                hint = item["hint"]
                if (not isinstance(hint, str) or not 1 <= len(hint) <= 100
                        or hint.strip() != hint or not all(ch.isprintable() for ch in hint)):
                    raise ValueError("invalid calendar attendee hint")
                entry["hint"] = hint
            normalized.append(entry)
        if not normalized:
            raise ValueError("invalid calendar attendees")
        normalized.sort(key=lambda a: a["union_id"])
        extra["attendees"] = normalized
    return extra


def calendar_write_plan(source, *, summary, start, end, time_zone=None, is_all_day=False,
                        description=None, location=None, reminder_minutes=None, online_meeting=False,
                        attendees=None):
    args = _build_event_arguments(
        summary=summary, start=start, end=end, time_zone=time_zone, is_all_day=is_all_day,
        description=description, location=location,
        reminder_minutes=reminder_minutes, online_meeting=online_meeting,
        attendees=attendees,
    )
    return WritePlan(CREATE_TOOL, PROVIDER, _resource(source), args)


def calendar_update_plan(source, *, event_id, summary, start, end, time_zone=None, is_all_day=False,
                         description=None, location=None, reminder_minutes=None, online_meeting=False,
                         meeting_guard=None):
    _segment(event_id)
    args = _build_event_arguments(
        summary=summary, start=start, end=end, time_zone=time_zone, is_all_day=is_all_day,
        description=description, location=location,
        reminder_minutes=reminder_minutes, online_meeting=online_meeting,
    )
    if meeting_guard is not None:
        if is_all_day or args.keys() & {"reminder_minutes"}:
            raise ValueError("an existing meeting update may only change timed window, location, description, or online meeting")
        args["meeting_guard"] = parse_meeting_guard(meeting_guard)
    return WritePlan(UPDATE_TOOL, PROVIDER, _event_resource(source, event_id), {"event_id": event_id, **args})


def calendar_delete_plan(source, *, event_id, meeting_guard=None):
    _segment(event_id)
    args = {"event_id": event_id}
    if meeting_guard is not None:
        args["meeting_guard"] = parse_meeting_guard(meeting_guard)
    return WritePlan(DELETE_TOOL, PROVIDER, _event_resource(source, event_id), args)


def calendar_participant_plan(source, *, action, event_id, summary, start, end, time_zone=None,
                              is_all_day=False, attendees, participant_guard):
    _segment(event_id)
    if action not in ("add_attendees", "remove_attendees"):
        raise ValueError("invalid participant action")
    args = _build_event_arguments(summary=summary, start=start, end=end, time_zone=time_zone,
                                  is_all_day=is_all_day, attendees=attendees)
    if any(a["union_id"] == source.calendar_user_id for a in args["attendees"]):
        raise ValueError("cannot change the organizer's attendance")
    guard = parse_participant_guard(participant_guard)
    direction = 1 if action == "add_attendees" else -1
    if guard["after_count"] - guard["before_count"] != direction * len(args["attendees"]) or guard["before"] == guard["after"]:
        raise ValueError("invalid participant delta")
    tool = ADD_ATTENDEES_TOOL if direction == 1 else REMOVE_ATTENDEES_TOOL
    path = _event_resource(source, event_id) + "/attendees"
    if direction == -1:
        path += "/batchRemove"
    return WritePlan(tool, PROVIDER, path, {"event_id": event_id, **args, "participant_guard": guard})


def _build_event_arguments(*, summary, start, end, time_zone=None, is_all_day=False,
                           description=None, location=None, reminder_minutes=None, online_meeting=False,
                           attendees=None):
    if not isinstance(summary, str) or not summary.strip() or type(is_all_day) is not bool:
        raise ValueError("invalid calendar event")
    extra = _validate_optional(
        description=description, location=location,
        reminder_minutes=reminder_minutes, online_meeting=online_meeting,
        attendees=attendees,
    )
    if is_all_day:
        if (type(start) is not date or type(end) is not date or time_zone is not None
                or start >= end or (end - start) > timedelta(days=MAX_ALL_DAY_SPAN)):
            raise ValueError("invalid all-day calendar event")
        return {
            "summary": summary, "is_all_day": True,
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            **extra,
        }
    if (not isinstance(time_zone, str)
            or not isinstance(start, datetime) or not isinstance(end, datetime) or start.utcoffset() is None
            or end.utcoffset() is None or start.astimezone(timezone.utc) >= end.astimezone(timezone.utc)):
        raise ValueError("invalid timed calendar event")
    zone = ZoneInfo(time_zone)
    return {
        "summary": summary, "start": start.astimezone(timezone.utc).isoformat(),
        "end": end.astimezone(timezone.utc).isoformat(), "time_zone": zone.key,
        **extra,
    }


def _request_body(source, plan):
    if plan.tool in PARTICIPANT_TOOLS:
        args = plan.arguments
        all_day = args.get("is_all_day", False)
        if all_day:
            start, end = (date.fromisoformat(args[key]) for key in ("start_date", "end_date"))
        else:
            start, end = (datetime.fromisoformat(args[key]) for key in ("start", "end"))
        action = "add_attendees" if plan.tool == ADD_ATTENDEES_TOOL else "remove_attendees"
        canonical = calendar_participant_plan(
            source, action=action, event_id=args["event_id"], summary=args["summary"], start=start, end=end,
            time_zone=args.get("time_zone"), is_all_day=all_day, attendees=args["attendees"],
            participant_guard=args["participant_guard"],
        )
        if canonical != plan:
            raise ValueError("expected exact confirmed participant plan")
        key = "attendeesToAdd" if plan.tool == ADD_ATTENDEES_TOOL else "attendeesToRemove"
        return {key: [{"id": a["union_id"]} for a in args["attendees"]]}
    if plan.tool == DELETE_TOOL:
        event_id = plan.arguments.get("event_id")
        if calendar_delete_plan(source, event_id=event_id, meeting_guard=plan.arguments.get("meeting_guard")) != plan:
            raise ValueError("expected the exact confirmed calendar delete plan")
        return {"id": event_id}
    if plan.tool not in (CREATE_TOOL, UPDATE_TOOL):
        raise ValueError("unsupported calendar write tool")
    args = plan.arguments
    is_all_day = bool(args.get("is_all_day", False))
    optional = {
        "description": args.get("description"),
        "location": args.get("location"),
        "reminder_minutes": args.get("reminder_minutes"),
        "online_meeting": bool(args.get("online_meeting", False)),
    }
    create_optional = {**optional, "attendees": args.get("attendees")}
    if is_all_day:
        start_day = date.fromisoformat(args["start_date"])
        end_day = date.fromisoformat(args["end_date"])
        if plan.tool == UPDATE_TOOL:
            canonical = calendar_update_plan(
                source, event_id=args["event_id"], summary=args["summary"],
                start=start_day, end=end_day, is_all_day=True, **optional,
            )
        else:
            canonical = calendar_write_plan(
                source, summary=args["summary"], start=start_day, end=end_day, is_all_day=True, **create_optional,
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
        if plan.tool == UPDATE_TOOL:
            canonical = calendar_update_plan(
                source, event_id=args["event_id"], summary=args["summary"],
                start=start, end=end, time_zone=args["time_zone"], meeting_guard=args.get("meeting_guard"), **optional,
            )
        else:
            canonical = calendar_write_plan(
                source, summary=args["summary"], start=start, end=end, time_zone=args["time_zone"], **create_optional,
            )
        if canonical != plan:
            raise ValueError("expected the exact confirmed calendar plan")
        zone = ZoneInfo(args["time_zone"])
        body = {
            "summary": args["summary"], "isAllDay": False,
            "start": {"dateTime": start.astimezone(zone).isoformat(), "timeZone": zone.key},
            "end": {"dateTime": end.astimezone(zone).isoformat(), "timeZone": zone.key},
        }
    if plan.tool == UPDATE_TOOL:
        body["id"] = args["event_id"]
        if "meeting_guard" in args:
            del body["summary"]
    if "description" in args:
        body["description"] = args["description"]
    if "location" in args:
        body["location"] = {"displayName": args["location"]}
    if "reminder_minutes" in args:
        body["reminders"] = [{"method": "dingtalk", "minutes": args["reminder_minutes"]}]
    if args.get("online_meeting") is True:
        body["onlineMeetingInfo"] = {"type": "dingtalk"}
    if "attendees" in args:
        body["attendees"] = [{"id": a["union_id"]} for a in args["attendees"]]
    return body


def fetch_calendar_event_detail(source, event_id):
    """Fetch full event detail for a single event on the verified owner's main calendar."""
    if source.grant_is_current() is not True:
        return None
    path = _event_resource(source, event_id)
    body = _provider_json(requests.get, source, path, params={"maxAttendees": CALENDAR_DETAIL_ATTENDEE_LIMIT})
    if not isinstance(body, dict) or body.get("id") != event_id:
        return None
    attendees = body.get("attendees")
    if isinstance(attendees, list) and len(attendees) >= CALENDAR_DETAIL_ATTENDEE_LIMIT:
        # A response at the requested limit may have omitted participants.
        return None
    if source.grant_is_current() is not True:
        return None
    return body


def _attendee_ids(source, detail):
    rows = detail.get("attendees")
    # A response at the requested limit may be truncated, so it cannot prove the
    # complete attendee snapshot required for a meeting mutation guard.
    if not isinstance(rows, list) or len(rows) >= CALENDAR_DETAIL_ATTENDEE_LIMIT:
        return None
    identities = set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        uid = row.get("id")
        if uid == source.calendar_user_id or (row.get("self") is True and uid is None):
            continue
        if (row.get("self") is True or not isinstance(uid, str) or not 1 <= len(uid) <= 512
                or uid in (".", "..") or not uid.isprintable() or any(ch.isspace() for ch in uid)):
            return None
        identities.add(uid)
    return sorted(identities)


def _is_organizer(source, detail):
    organizer = detail.get("organizer")
    return (isinstance(organizer, dict) and organizer.get("self") is True
            and organizer.get("id", source.calendar_user_id) == source.calendar_user_id)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def calendar_meeting_guard(source, detail):
    """Capture a confirmed organizer's nonrecurring meeting using only compact fingerprints."""
    if (not _is_organizer(source, detail) or detail.get("recurrence") or detail.get("seriesMasterId")
            or detail.get("status") == "cancelled"):
        return None
    ids = _attendee_ids(source, detail)
    if not ids:
        return None
    try:
        event = _event(detail)
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    attendees = _fingerprint(ids)
    snapshot = _fingerprint([
        event.ref, event.summary, event.start.isoformat(), event.end.isoformat(), attendees,
        {key: detail.get(key) for key in ("updateTime", "description", "location", "reminders", "onlineMeetingInfo")},
    ])
    return {"snapshot": snapshot, "attendees": attendees, "count": len(ids)}


def _participant_state(source, detail):
    if (not isinstance(detail, dict) or not _is_organizer(source, detail)
            or detail.get("recurrence") or detail.get("seriesMasterId")
            or str(detail.get("status", "")).casefold() in {"cancelled", "canceled"}):
        return None
    ids = _attendee_ids(source, detail)
    if ids is None:
        return None
    try:
        event = _event(detail)
        if not event.ref:
            return None
        fields = _fingerprint([
            event.ref, event.summary, event.start.isoformat(), event.end.isoformat(),
            {key: detail.get(key) for key in ("description", "location", "reminders", "onlineMeetingInfo", "isAllDay",
                                              "start", "end", "organizer")},
        ])
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    # Attendee details of unaffected members (role, name, response status) are
    # provider controlled; guard identity set and non-roster fields, not responses.
    return ids, fields, _fingerprint([fields, ids, detail.get("updateTime")])


def calendar_participant_guard(source, detail, action, delta):
    state = _participant_state(source, detail)
    if state is None:
        return None
    before, fields, snapshot = state
    ids = {a["union_id"] for a in delta}
    if not ids or source.calendar_user_id in ids:
        return None
    if action == "add_attendees" and not ids & set(before):
        after = set(before) | ids
    elif action == "remove_attendees" and ids <= set(before):
        after = set(before) - ids
    else:
        return None
    if len(after) >= CALENDAR_DETAIL_ATTENDEE_LIMIT:
        return None
    return {"snapshot": snapshot, "event_fields": fields, "before": _fingerprint(before),
            "after": _fingerprint(sorted(after)), "before_count": len(before), "after_count": len(after)}


def meeting_mutation_is_current(source, plan):
    if plan.tool in PARTICIPANT_TOOLS:
        detail = fetch_calendar_event_detail(source, plan.arguments["event_id"])
        action = "add_attendees" if plan.tool == ADD_ATTENDEES_TOOL else "remove_attendees"
        return calendar_participant_guard(source, detail, action, plan.arguments["attendees"]) == plan.arguments["participant_guard"]
    guard = plan.arguments.get("meeting_guard")
    if guard is None:
        return True
    detail = fetch_calendar_event_detail(source, plan.arguments["event_id"])
    return detail is not None and calendar_meeting_guard(source, detail) == guard


def _matches_task(conn, lease, source):
    actor, _, kind, _ = _require_owner(conn, lease)
    return (kind == "private" and source.principal == Principal(lease.tenant, lease.installation, actor)
            and source.grant_is_current() is True)


def _provider_response(method, source, path, **kwargs):
    try:
        return method(ORIGIN + path, headers={"x-acs-dingtalk-access-token": source.access_token},
                      timeout=(3, 8), allow_redirects=False, **kwargs)
    except requests.RequestException:
        return None


def _provider_json(method, source, path, **kwargs):
    response = _provider_response(method, source, path, **kwargs)
    if response is None or response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def submit_calendar_write(conn, lease, source, plan):
    """Return the operation ID after recording acceptance or uncertainty; never retry mutations."""
    body = _request_body(source, plan)
    with conn.transaction():
        if not _matches_task(conn, lease, source):
            return None
    if not meeting_mutation_is_current(source, plan):
        return None
    operation_id = reserve_write(conn, lease, plan)
    if operation_id is None:
        return None
    receipt = None
    if source.grant_is_current() is True:
        if plan.tool == CREATE_TOOL:
            result = _provider_json(requests.post, source, plan.resource, json=body)
            if isinstance(result, dict):
                try:
                    _segment(result.get("id"))
                    receipt = result["id"]
                except ValueError:
                    pass
        elif plan.tool == UPDATE_TOOL:
            result = _provider_json(requests.put, source, plan.resource, json=body)
            if isinstance(result, dict) and result.get("id") == plan.arguments["event_id"]:
                receipt = plan.arguments["event_id"]
        elif plan.tool in PARTICIPANT_TOOLS:
            # Official SDK 2.2.43 AddAttendee and RemoveAttendee return status only.
            # Both are POST to dedicated delta endpoints, never event replacement.
            resp = _provider_response(requests.post, source, plan.resource, json=body)
            if resp is not None and resp.status_code in (200, 204):
                receipt = plan.arguments["event_id"]
        elif plan.tool == DELETE_TOOL:
            resp = _provider_response(requests.delete, source, plan.resource)
            if resp is not None and resp.status_code in (200, 204):
                receipt = plan.arguments["event_id"]
    with conn.transaction():
        if not record_write_receipt(conn, lease, operation_id, receipt):
            return None
    return operation_id


def _store_verified_calendar_context(conn, lease, source, plan, receipt, session_cipher):
    if session_cipher is None or source.credential_ref is None:
        return
    from eureka.agent.session import ReadTurn
    from eureka.tasks.session_memory import store_turn

    if plan.tool == DELETE_TOOL:
        turn = ReadTurn("calendar_write", summary="已取消并回查确认的日程")
    else:
        args = plan.arguments
        zone = ZoneInfo("Asia/Shanghai")
        if args.get("is_all_day"):
            first = date.fromisoformat(args["start_date"])
            last = date.fromisoformat(args["end_date"]) - timedelta(days=1)
        else:
            first = datetime.fromisoformat(args["start"]).astimezone(zone).date()
            last = (datetime.fromisoformat(args["end"]) - timedelta(microseconds=1)).astimezone(zone).date()
        summary = " ".join(args["summary"].split())[:75]
        label = {
            CREATE_TOOL: "已创建并回查确认",
            ADD_ATTENDEES_TOOL: "已添加参会人并回查确认",
            REMOVE_ATTENDEES_TOOL: "已移除参会人并回查确认",
        }.get(plan.tool, "已修改并回查确认") + "：" + summary
        turn = ReadTurn("calendar_write", dates=(first.isoformat(), last.isoformat()),
                        summary=label, references=(("E", receipt, label),))
    store_turn(conn, lease, source.principal, session_cipher, source.credential_ref, turn,
               "calendar_verified_v1", verified_calendar=True)


def verify_calendar_write(conn, lease, source, plan, operation_id, *, session_cipher=None):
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
    if plan.tool == DELETE_TOOL:
        resp = _provider_response(requests.get, source, plan.resource)
        if resp is None:
            return False
        deleted = False
        if resp.status_code == 404:
            deleted = True
        elif resp.status_code == 200:
            try:
                body = resp.json()
                deleted = isinstance(body, dict) and body.get("id") == receipt and body.get("status") == "cancelled"
            except ValueError:
                deleted = False
        if not deleted:
            return False
        observed = calendar_delete_plan(source, event_id=receipt, meeting_guard=plan.arguments.get("meeting_guard"))
        with conn.transaction():
            if not _matches_task(conn, lease, source) or not record_write_readback(
                conn, lease, plan, operation_id, WriteReadback(receipt, observed),
            ):
                return False
            _store_verified_calendar_context(conn, lease, source, plan, receipt, session_cipher)
            finish_with_reply(conn, lease, template="calendar_verified_v1")
        verified_write(lease, operation_id, plan.tool)
        return True

    body = fetch_calendar_event_detail(source, receipt)
    observed = observed_calendar_plan(source, plan, receipt, body)
    if observed is None:
        return False
    with conn.transaction():
        if not _matches_task(conn, lease, source) or not record_write_readback(
            conn, lease, plan, operation_id, WriteReadback(receipt, observed),
        ):
            return False
        _store_verified_calendar_context(conn, lease, source, plan, receipt, session_cipher)
        finish_with_reply(conn, lease, template="calendar_verified_v1")
    verified_write(lease, operation_id, plan.tool)
    return True


def observed_calendar_plan(source, plan, receipt, body):
    """Normalize independently retrieved create/update state for single and batch verification."""
    if plan.tool in PARTICIPANT_TOOLS:
        if receipt != plan.arguments["event_id"] or not isinstance(body, dict) or body.get("id") != receipt:
            return None
        state = _participant_state(source, body)
        if state is None:
            return None
        ids, fields, _ = state
        guard = plan.arguments["participant_guard"]
        if (fields != guard["event_fields"] or len(ids) != guard["after_count"]
                or _fingerprint(ids) != guard["after"]):
            return None
        return plan
    expected_all_day = bool(plan.arguments.get("is_all_day", False))
    if not isinstance(body, dict) or body.get("id") != receipt or body.get("isAllDay") is not expected_all_day:
        return None
    attendees = body.get("attendees")
    expected_attendees = plan.arguments.get("attendees")
    meeting_guard = plan.arguments.get("meeting_guard")
    if (not isinstance(attendees, list) or any(not isinstance(a, dict) for a in attendees)
            or body.get("recurrence") or body.get("seriesMasterId")
            or body.get("status") == "cancelled"):
        return None
    if meeting_guard:
        ids = _attendee_ids(source, body)
        if (not _is_organizer(source, body) or ids is None or len(ids) != meeting_guard["count"]
                or _fingerprint(ids) != meeting_guard["attendees"]):
            return None
    elif expected_attendees:
        if _attendee_ids(source, body) != sorted(a["union_id"] for a in expected_attendees):
            return None
    elif any(a.get("self") is not True or a.get("id") not in (None, source.calendar_user_id)
             for a in attendees):
        return None
    observed_optional = {}
    if meeting_guard:
        observed_optional["meeting_guard"] = meeting_guard
    if expected_attendees:
        observed_optional["attendees"] = expected_attendees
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
                if ((type(raw_min) is int and raw_min == expected_minutes)
                        or (isinstance(raw_min, str) and raw_min == str(expected_minutes))):
                    matched = expected_minutes
                    break
        observed_optional["reminder_minutes"] = matched
    if plan.arguments.get("online_meeting") is True:
        meeting = body.get("onlineMeetingInfo")
        observed_optional["online_meeting"] = isinstance(meeting, dict) and meeting.get("type") == "dingtalk"
    try:
        actual = _event(body)
        builder = calendar_update_plan if plan.tool == UPDATE_TOOL else calendar_write_plan
        extra_id = {"event_id": actual.ref} if plan.tool == UPDATE_TOOL else {}
        if expected_all_day:
            observed = builder(
                source, **extra_id, summary=actual.summary, start=actual.start, end=actual.end,
                is_all_day=True, **observed_optional,
            )
        else:
            zone = body["start"]["timeZone"]
            if body["end"]["timeZone"] != zone:
                return None
            observed = builder(
                source, **extra_id, summary=actual.summary, start=actual.start, end=actual.end,
                time_zone=zone, **observed_optional,
            )
    except (ValueError, TypeError, KeyError, OverflowError, ZoneInfoNotFoundError):
        return None
    return observed
