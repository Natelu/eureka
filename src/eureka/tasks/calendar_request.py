"""Validate the pilot's explicit calendar create request (legacy text or structured JSON)."""
from datetime import date, datetime, timedelta
import json
import re
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

COMMAND = "calendar_write"
PROPOSE_COMMAND = "/propose-calendar"
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})")
DATE_ONLY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_REMINDER_MINUTES = 40320
MAX_ALL_DAY_SPAN = 14
MAX_ATTENDEES = 10
MAX_EVENT_ATTENDEES = 5000
ALLOWED_JSON_KEYS = frozenset({
    "action", "event_id", "original_summary", "original_time_text", "original_location",
    "summary", "is_all_day", "start", "end", "time_zone",
    "start_date", "end_date", "description", "location", "reminder_minutes", "online_meeting",
    "attendees", "freebusy_note", "meeting_guard", "participant_guard",
})
VALID_ACTIONS = frozenset({"create", "update", "delete", "add_attendees", "remove_attendees"})
_BOUND_DRAFT_PREFIX = "calendar-draft-v1\n"


def bind_calendar_request(request, credential_ref):
    return f"{_BOUND_DRAFT_PREFIX}{credential_ref}\n{request}"


def parse_queued_calendar_request(request):
    if not request.startswith(_BOUND_DRAFT_PREFIX):
        return parse_calendar_request(request), None
    credential, payload = request.removeprefix(_BOUND_DRAFT_PREFIX).split("\n", 1)
    return parse_calendar_request(payload), UUID(credential)


def _single_line(value, *, max_len):
    if (not isinstance(value, str) or not 1 <= len(value) <= max_len
            or value.strip() != value or not all(ch.isprintable() for ch in value)):
        raise ValueError("invalid single-line calendar field")
    return value


def _multiline(value, *, max_len):
    if (not isinstance(value, str) or not 1 <= len(value) <= max_len
            or not value.strip()
            or not all(ch.isprintable() or ch == "\n" for ch in value)):
        raise ValueError("invalid calendar description")
    return value.strip()


def _parse_attendees(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ATTENDEES:
        raise ValueError("invalid calendar attendees")
    seen: set[str] = set()
    normalized: list[dict] = []
    for item in raw:
        if not isinstance(item, dict) or not set(item.keys()).issubset({"union_id", "name", "hint"}):
            raise ValueError("invalid calendar attendee item")
        uid = item.get("union_id")
        if (not isinstance(uid, str) or not 1 <= len(uid) <= 512 or uid.strip() != uid
                or any(ch.isspace() for ch in uid) or uid in (".", "..")):
            raise ValueError("invalid calendar attendee union_id")
        if uid in seen:
            continue
        seen.add(uid)
        entry = {"union_id": uid, "name": _single_line(item.get("name"), max_len=60)}
        if item.get("hint") not in (None, ""):
            entry["hint"] = _single_line(item["hint"], max_len=100)
        normalized.append(entry)
    if not normalized:
        raise ValueError("invalid calendar attendees")
    normalized.sort(key=lambda a: a["union_id"])
    return normalized


def _parse_optional_fields(payload):
    extra = {}
    if "description" in payload and payload["description"] is not None:
        extra["description"] = _multiline(payload["description"], max_len=1000)
    if "location" in payload and payload["location"] is not None:
        extra["location"] = _single_line(payload["location"], max_len=120)
    if "reminder_minutes" in payload and payload["reminder_minutes"] is not None:
        minutes = payload["reminder_minutes"]
        if type(minutes) is not int or not 0 <= minutes <= MAX_REMINDER_MINUTES:
            raise ValueError("invalid calendar reminder minutes")
        extra["reminder_minutes"] = minutes
    if "online_meeting" in payload and payload["online_meeting"] is not None:
        if type(payload["online_meeting"]) is not bool:
            raise ValueError("invalid calendar online meeting flag")
        if payload["online_meeting"]:
            extra["online_meeting"] = True
    if "attendees" in payload and payload["attendees"] is not None:
        extra["attendees"] = _parse_attendees(payload["attendees"])
    return extra


def serialize_calendar_request(payload: dict) -> str:
    """Validate and serialize a structured calendar request to canonical JSON."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    parse_calendar_request(text)
    return text


def parse_calendar_request(request):
    if not isinstance(request, str) or not 1 <= len(request.encode()) <= 4096:
        raise ValueError("invalid calendar request")
    if request.startswith("{"):
        return _parse_json_request(request)
    if len(request.encode()) > 1024:
        raise ValueError("invalid calendar request")
    parts = request.split(maxsplit=3)
    if len(parts) != 4:
        raise ValueError("invalid calendar request")
    start_text, end_text, zone_name, summary = parts
    if (len(summary) > 120 or not all(character.isprintable() for character in summary)
            or not TIMESTAMP.fullmatch(start_text) or not TIMESTAMP.fullmatch(end_text)):
        raise ValueError("invalid calendar request")
    try:
        start, end = datetime.fromisoformat(start_text), datetime.fromisoformat(end_text)
        zone = ZoneInfo(zone_name)
        valid_offset = all(value.astimezone(zone).utcoffset() == value.utcoffset() for value in (start, end))
    except (ValueError, ZoneInfoNotFoundError, OverflowError):
        raise ValueError("invalid calendar request") from None
    if not valid_offset or start >= end:
        raise ValueError("invalid calendar request")
    return dict(summary=summary, start=start, end=end, time_zone=zone.key)


def _event_id(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 512 or value.strip() != value or value in (".", ".."):
        raise ValueError("invalid calendar event id")
    return value


def parse_meeting_guard(value):
    if (not isinstance(value, dict) or value.keys() != {"snapshot", "attendees", "count"}
            or type(value["count"]) is not int or not 1 <= value["count"] < MAX_EVENT_ATTENDEES
            or any(not isinstance(value[key], str) or not re.fullmatch(r"[0-9a-f]{64}", value[key])
                   for key in ("snapshot", "attendees"))):
        raise ValueError("invalid calendar meeting guard")
    return dict(value)


def parse_participant_guard(value):
    keys = {"snapshot", "event_fields", "before", "after", "before_count", "after_count"}
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError("invalid participant guard")
    for key in ("snapshot", "event_fields", "before", "after"):
        if not isinstance(value[key], str) or not re.fullmatch(r"[0-9a-f]{64}", value[key]):
            raise ValueError("invalid participant guard")
    for key in ("before_count", "after_count"):
        if type(value[key]) is not int or not 0 <= value[key] < 500:
            raise ValueError("invalid participant guard count")
    return dict(value)


def _parse_json_request(request):
    try:
        payload = json.loads(request)
    except ValueError:
        raise ValueError("invalid calendar request") from None
    if not isinstance(payload, dict) or not set(payload.keys()).issubset(ALLOWED_JSON_KEYS):
        raise ValueError("invalid calendar request")
    action = payload.get("action", "create")
    if not isinstance(action, str) or action not in VALID_ACTIONS:
        raise ValueError("invalid calendar request")
    participant_action = action in ("add_attendees", "remove_attendees")
    guard = {}
    if participant_action:
        if set(payload) - {"action", "event_id", "original_summary", "original_time_text", "original_location",
                           "attendees", "participant_guard", "summary", "is_all_day", "start", "end", "time_zone",
                           "start_date", "end_date"}:
            raise ValueError("participant changes cannot modify event fields")
        guard["participant_guard"] = parse_participant_guard(payload.get("participant_guard"))
        if not payload.get("attendees") or not payload.get("original_summary") or not payload.get("original_time_text"):
            raise ValueError("participant changes require verified preview and attendee delta")
    elif "participant_guard" in payload:
        raise ValueError("participant guard requires a participant action")
    if "meeting_guard" in payload:
        if action == "create":
            raise ValueError("meeting guard requires an existing event")
        guard["meeting_guard"] = parse_meeting_guard(payload["meeting_guard"])
    preview = {}
    if payload.get("original_summary") is not None:
        preview["original_summary"] = _single_line(payload["original_summary"], max_len=120)
    if payload.get("original_time_text") is not None:
        preview["original_time_text"] = _single_line(payload["original_time_text"], max_len=120)
    if payload.get("original_location") is not None:
        preview["original_location"] = _single_line(payload["original_location"], max_len=120)
    if payload.get("freebusy_note") is not None:
        preview["freebusy_note"] = _single_line(payload["freebusy_note"], max_len=300)
    if action == "delete":
        event_id = _event_id(payload.get("event_id"))
        if "original_summary" not in preview:
            raise ValueError("invalid calendar delete request")
        return {"action": "delete", "event_id": event_id, **preview, **guard}

    event_id = None
    if action == "update" or participant_action:
        event_id = _event_id(payload.get("event_id"))
    elif payload.get("event_id") is not None:
        raise ValueError("invalid calendar request")

    summary = _single_line(payload.get("summary"), max_len=120)
    is_all_day = payload.get("is_all_day", False)
    if type(is_all_day) is not bool:
        raise ValueError("invalid calendar request")
    extra = _parse_optional_fields(payload)
    if action != "create" and not participant_action and "attendees" in extra:
        raise ValueError("attendees are only supported on calendar create")
    base = {"summary": summary, **extra, **guard}
    if "freebusy_note" in preview:
        base["freebusy_note"] = preview["freebusy_note"]
    if action == "update" or participant_action:
        base["action"] = action
        base["event_id"] = event_id
        for key in ("original_summary", "original_time_text", "original_location"):
            if key in preview:
                base[key] = preview[key]
    if is_all_day:
        if any(payload.get(k) is not None for k in ("start", "end", "time_zone")):
            raise ValueError("invalid calendar request")
        start_raw, end_raw = payload.get("start_date"), payload.get("end_date")
        if (not isinstance(start_raw, str) or not isinstance(end_raw, str)
                or not DATE_ONLY.fullmatch(start_raw) or not DATE_ONLY.fullmatch(end_raw)):
            raise ValueError("invalid calendar request")
        try:
            start_day, end_day = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
        except ValueError:
            raise ValueError("invalid calendar request") from None
        # Stored end_date is exclusive (T+1), matching DingTalk's all-day contract.
        if (not 2000 <= start_day.year <= 2100 or not 2000 <= end_day.year <= 2100
                or start_day >= end_day or (end_day - start_day) > timedelta(days=MAX_ALL_DAY_SPAN)):
            raise ValueError("invalid calendar request")
        return dict(is_all_day=True, start=start_day, end=end_day, **base)
    if any(payload.get(k) is not None for k in ("start_date", "end_date")):
        raise ValueError("invalid calendar request")
    start_text, end_text, zone_name = payload.get("start"), payload.get("end"), payload.get("time_zone")
    if (not isinstance(start_text, str) or not isinstance(end_text, str) or not isinstance(zone_name, str)
            or not TIMESTAMP.fullmatch(start_text) or not TIMESTAMP.fullmatch(end_text)):
        raise ValueError("invalid calendar request")
    try:
        start, end = datetime.fromisoformat(start_text), datetime.fromisoformat(end_text)
        zone = ZoneInfo(zone_name)
        valid_offset = all(value.astimezone(zone).utcoffset() == value.utcoffset() for value in (start, end))
    except (ValueError, ZoneInfoNotFoundError, OverflowError):
        raise ValueError("invalid calendar request") from None
    if not valid_offset or start >= end:
        raise ValueError("invalid calendar request")
    return dict(is_all_day=False, start=start, end=end, time_zone=zone.key, **base)


def meeting_card_time(req: dict) -> str:
    """Compact first line of the meeting form; render local times from the draft."""
    if req.get("is_all_day"):
        start, last = req["start"], req["end"] - timedelta(days=1)
        span = start.strftime("%m-%d")
        if last != start:
            span += f" 至 {last:%m-%d}"
        return f"待建会议：{span} 全天"
    zone = ZoneInfo(req["time_zone"])
    start, end = req["start"].astimezone(zone), req["end"].astimezone(zone)
    if start.date() == end.date():
        span = f"{start:%m-%d %H:%M}–{end:%H:%M}"
    else:
        span = f"{start:%m-%d %H:%M} 至 {end:%m-%d %H:%M}"
    zone_label = "北京时间" if zone.key == "Asia/Shanghai" else zone.key
    return f"待建会议：{span}（{zone_label}）"
