"""Model-facing tools for reading and proposing changes to the employee's calendar."""

from dataclasses import replace
from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from eureka.integrations.dingtalk.dws_groups import MAX_GROUP_NAME
from eureka.tasks.batch_selection import MAX_BATCH_ITEMS
from eureka.tasks.calendar_request import (
    MAX_ALL_DAY_SPAN, MAX_ATTENDEES, MAX_REMINDER_MINUTES, TIMESTAMP,
    parse_calendar_request, serialize_calendar_request,
)
from eureka.tools.gateway import CALENDAR_RANGE_TOOL, MAX_CALENDAR_DAYS
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.workplace.query import parse_people_names


CALENDAR_FUNCTION = "list_my_calendar_today"
CALENDAR_RANGE_FUNCTION = "list_my_calendar_events"
CALENDAR_PROPOSE_FUNCTION = "propose_my_calendar_event"
CALENDAR_PROPOSE_TOOL = "workplace.calendar.propose_event"
CALENDAR_BATCH_CREATE_FUNCTION = "propose_my_calendar_batch_create"
CALENDAR_BATCH_CREATE_TOOL = "workplace.calendar.propose_batch_create"
CALENDAR_UPDATE_FUNCTION = "propose_my_calendar_update"
CALENDAR_UPDATE_TOOL = "workplace.calendar.propose_update"
CALENDAR_CANCEL_FUNCTION = "propose_my_calendar_cancel"
CALENDAR_CANCEL_TOOL = "workplace.calendar.propose_cancel"
CALENDAR_MANAGE_FUNCTION = "manage_my_calendar_events"
CALENDAR_MANAGE_TOOL = "workplace.calendar.manage_events"
DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TIME_HM = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
FLEXIBLE_TIMESTAMP = re.compile(
    r"^([0-9]{4})[-/]([0-9]{1,2})[-/]([0-9]{1,2})[T ]([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]{1,6})?)?\s*(Z|[+-][0-9]{2}:?[0-9]{2})?$"
)
SHANGHAI_ZONE = ZoneInfo("Asia/Shanghai")
DEFAULT_EVENT_DURATION = timedelta(minutes=30)
MAX_OFFSET_MINUTES = 7 * 24 * 60


def _parse_calendar_dates(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments.keys()) != {"start_date", "end_date"}:
        raise ValueError("unexpected calendar arguments")
    start_raw, end_raw = arguments["start_date"], arguments["end_date"]
    if (not isinstance(start_raw, str) or not isinstance(end_raw, str)
            or not DATE_TEXT.fullmatch(start_raw) or not DATE_TEXT.fullmatch(end_raw)):
        raise ValueError("invalid date format")
    start_day, end_day = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
    if (not 2000 <= start_day.year <= 2100 or not 2000 <= end_day.year <= 2100
            or start_day > end_day or (end_day - start_day).days >= MAX_CALENDAR_DAYS):
        raise ValueError("calendar date range out of bounds")
    return ToolProposal(CALENDAR_RANGE_TOOL, start_day, end_day)


CALENDAR_RANGE = ModelTool(
    CALENDAR_RANGE_FUNCTION,
    CALENDAR_RANGE_TOOL,
    "Read-only query: list events in the current employee's main calendar for an inclusive Beijing date range "
    f"(YYYY-MM-DD, up to {MAX_CALENDAR_DAYS} days). Same date for one day. "
    "View schedule ONLY; NEVER call before creating/modifying/cancelling events.",
    {
        "type": "object",
        "properties": {
            "start_date": {"type": "string", "description": "Inclusive start date YYYY-MM-DD (Asia/Shanghai)"},
            "end_date": {"type": "string", "description": "Inclusive end date YYYY-MM-DD (Asia/Shanghai)"},
        },
        "required": ["start_date", "end_date"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_calendar_dates,
)


ALLOWED_CALENDAR_PROPOSE_KEYS = frozenset({
    "summary", "is_all_day", "start_at", "end_at", "start_date", "end_date",
    "location", "description", "reminder_minutes", "online_meeting",
})
ALLOWED_CALENDAR_MEETING_PROPOSE_KEYS = ALLOWED_CALENDAR_PROPOSE_KEYS | frozenset({
    "attendee_names", "attendee_group_name",
})


def _parse_attendee_group_name(raw) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or "\n" in raw or "\r" in raw:
        raise ValueError("invalid attendee_group_name")
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_GROUP_NAME or not cleaned.isprintable():
        raise ValueError("invalid attendee_group_name")
    return cleaned


def _parse_calendar_datetime(raw, *, field_name: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"missing calendar {field_name}")
    match = FLEXIBLE_TIMESTAMP.fullmatch(raw.strip())
    if not match:
        raise ValueError(f"invalid calendar {field_name} format")
    year_s, month_s, day_s, hour_s, min_s, sec_s, offset_part = match.groups()
    if offset_part and offset_part != "Z" and ":" not in offset_part:
        offset_part = f"{offset_part[:3]}:{offset_part[3:]}"
    iso_text = (
        f"{int(year_s):04d}-{int(month_s):02d}-{int(day_s):02d}"
        f"T{int(hour_s):02d}:{int(min_s):02d}:{int(sec_s or 0):02d}"
        f"{offset_part or '+08:00'}"
    )
    try:
        dt = datetime.fromisoformat(iso_text).astimezone(SHANGHAI_ZONE)
    except (ValueError, OverflowError):
        raise ValueError(f"invalid calendar {field_name} format") from None
    if not 2000 <= dt.year <= 2100:
        raise ValueError(f"invalid calendar {field_name} format")
    return dt


def _parse_single_calendar_request(arguments) -> str:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(ALLOWED_CALENDAR_PROPOSE_KEYS):
        raise ValueError("unexpected calendar proposal arguments")
    summary = arguments.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("invalid calendar summary")
    summary = summary.strip()
    if len(summary) > 120 or not all(ch.isprintable() for ch in summary):
        raise ValueError("invalid calendar summary")
    is_all_day = arguments.get("is_all_day", False)
    if type(is_all_day) is not bool:
        raise ValueError("invalid calendar is_all_day flag")

    payload: dict = {"summary": summary, "is_all_day": is_all_day}
    if is_all_day:
        if any(arguments.get(k) not in (None, "") for k in ("start_at", "end_at")):
            raise ValueError("all-day event must not specify start_at/end_at")
        start_raw, end_raw = arguments.get("start_date"), arguments.get("end_date")
        if (not isinstance(start_raw, str) or not isinstance(end_raw, str)
                or not DATE_TEXT.fullmatch(start_raw.strip()) or not DATE_TEXT.fullmatch(end_raw.strip())):
            raise ValueError("invalid all-day date format")
        start_day = date.fromisoformat(start_raw.strip())
        end_inclusive = date.fromisoformat(end_raw.strip())
        if start_day > end_inclusive or (end_inclusive - start_day).days >= MAX_ALL_DAY_SPAN:
            raise ValueError("all-day date span out of bounds")
        # Convert inclusive model date to DingTalk's exclusive end date (T+1).
        payload["start_date"] = start_day.isoformat()
        payload["end_date"] = (end_inclusive + timedelta(days=1)).isoformat()
    else:
        if any(arguments.get(k) not in (None, "") for k in ("start_date", "end_date")):
            raise ValueError("timed event must not specify start_date/end_date")
        start_dt = _parse_calendar_datetime(arguments.get("start_at"), field_name="start_at")
        raw_end = arguments.get("end_at")
        if raw_end in (None, ""):
            end_dt = start_dt + DEFAULT_EVENT_DURATION
        else:
            end_dt = _parse_calendar_datetime(raw_end, field_name="end_at")
        if end_dt <= start_dt:
            raise ValueError("calendar end_at must be after start_at")
        payload.update({
            "start": start_dt.isoformat(timespec="seconds"),
            "end": end_dt.isoformat(timespec="seconds"),
            "time_zone": "Asia/Shanghai",
        })

    # Keep optional fields strictly absent unless explicitly populated by the model.
    if arguments.get("location") not in (None, ""):
        loc = arguments["location"]
        if not isinstance(loc, str) or not loc.strip():
            raise ValueError("invalid calendar location")
        payload["location"] = loc.strip()
    if arguments.get("description") not in (None, ""):
        desc = arguments["description"]
        if not isinstance(desc, str) or not desc.strip():
            raise ValueError("invalid calendar description")
        payload["description"] = desc.strip()
    if arguments.get("reminder_minutes") is not None:
        minutes = arguments["reminder_minutes"]
        if type(minutes) is not int or not 0 <= minutes <= MAX_REMINDER_MINUTES:
            raise ValueError("invalid reminder minutes")
        payload["reminder_minutes"] = minutes
    if arguments.get("online_meeting") is not None:
        if type(arguments["online_meeting"]) is not bool:
            raise ValueError("invalid online_meeting flag")
        if arguments["online_meeting"]:
            payload["online_meeting"] = True

    # Preserve simple text serialization for plain timed events without Tier 2 extras.
    if not is_all_day and set(payload.keys()) == {"summary", "is_all_day", "start", "end", "time_zone"}:
        request_text = f"{payload['start']} {payload['end']} Asia/Shanghai {summary}"
        parse_calendar_request(request_text)
        return request_text
    return serialize_calendar_request(payload)


def _parse_calendar_proposal(arguments) -> ToolProposal:
    if not isinstance(arguments, dict):
        raise ValueError("unexpected calendar proposal arguments")
    if "events" in arguments and arguments["events"] is not None:
        if set(arguments.keys()) != {"events"}:
            raise ValueError("calendar batch events cannot be combined with top-level event fields")
        return _parse_calendar_batch_create(arguments)
    if not set(arguments.keys()).issubset(ALLOWED_CALENDAR_MEETING_PROPOSE_KEYS):
        raise ValueError("unexpected calendar proposal arguments")
    attendee_names = parse_people_names(arguments.get("attendee_names"), max_people=MAX_ATTENDEES)
    attendee_group_name = _parse_attendee_group_name(arguments.get("attendee_group_name"))
    event_args = {
        k: v for k, v in arguments.items()
        if k not in ("attendee_names", "attendee_group_name")
    }
    return ToolProposal(
        CALENDAR_PROPOSE_TOOL,
        calendar_request=_parse_single_calendar_request(event_args),
        calendar_attendee_names=attendee_names,
        calendar_attendee_group_name=attendee_group_name,
    )


def _parse_calendar_batch_create(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments.keys()) != {"events"}:
        raise ValueError("unexpected calendar batch create arguments")
    events = arguments.get("events")
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_BATCH_ITEMS:
        raise ValueError("calendar batch create requires 1 to 10 events")
    parsed = tuple(_parse_single_calendar_request(item) for item in events)
    if len(parsed) == 1:
        return ToolProposal(CALENDAR_PROPOSE_TOOL, calendar_request=parsed[0])
    return ToolProposal(CALENDAR_BATCH_CREATE_TOOL, calendar_batch_create=parsed)


_CALENDAR_EVENT_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "Concise single-line event title (1-120 chars)"},
        "is_all_day": {"type": "boolean", "description": "Set true ONLY if the user explicitly asks for an all-day event; otherwise false"},
        "start_at": {"type": ["string", "null"], "description": "Required when is_all_day=false: start datetime ISO 8601 with +08:00 offset, e.g. 2026-12-22T15:00:00+08:00. Set null when is_all_day=true."},
        "end_at": {"type": ["string", "null"], "description": "End datetime ISO 8601 with +08:00 offset after start_at (e.g. 2026-12-22T16:00:00+08:00) when is_all_day=false; null if omitted or is_all_day=true."},
        "start_date": {"type": ["string", "null"], "description": "Required when is_all_day=true: inclusive start date YYYY-MM-DD. Omit/null when is_all_day=false."},
        "end_date": {"type": ["string", "null"], "description": "Required when is_all_day=true: inclusive end date YYYY-MM-DD (same as start_date for one day). Omit/null when is_all_day=false."},
        "location": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly specifies a place/room/address; otherwise OMIT."},
        "description": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly provides agenda/notes/description; otherwise OMIT."},
        "reminder_minutes": {"type": "integer", "description": f"OPTIONAL. Fill ONLY if user explicitly requests a reminder (0-{MAX_REMINDER_MINUTES} minutes before start); otherwise OMIT."},
        "online_meeting": {"type": ["boolean", "null"], "description": "Set true ONLY if user explicitly asks for a DingTalk video/online meeting; otherwise null."},
    },
    "required": ["summary", "is_all_day", "start_at", "end_at", "online_meeting"],
    "additionalProperties": False,
}

_CALENDAR_MEETING_SCHEMA = {
    "type": "object",
    "properties": {
        **_CALENDAR_EVENT_ITEM_SCHEMA["properties"],
        "attendee_names": {
            "type": ["array", "null"],
            "maxItems": MAX_ATTENDEES,
            "items": {"type": "string", "description": "Colleague's name (e.g. '李明', '王芳')"},
            "description": (
                "Fill ONLY when the user explicitly asks to invite specific colleagues to this meeting "
                "(e.g. '约李明和王芳明天下午3点开评审会' -> ['李明', '王芳']); otherwise null."
            ),
        },
        "attendee_group_name": {
            "type": ["string", "null"],
            "description": (
                "OPTIONAL. Fill ONLY when the user explicitly asks to invite ALL members of a named internal group "
                "(e.g. '明天下午3点给机器人测试群的所有人拉个交流会' -> '机器人测试群'); otherwise OMIT/null."
            ),
        },
    },
    "required": ["summary", "is_all_day", "start_at", "end_at", "online_meeting", "attendee_names"],
    "additionalProperties": False,
}

def _parse_solo_calendar_proposal(arguments):
    if isinstance(arguments, dict) and "attendee_names" in arguments:
        raise ValueError("attendees require the meeting tool variant")
    return _parse_calendar_proposal(arguments)


CALENDAR_PROPOSE = ModelTool(
    CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL,
    "Prepare a confirmation draft to create ONE single-person event on the requester's own main calendar "
    "(no other attendees). Call ONLY when the user wants to create a SINGLE event with a clear title and either "
    "(a) a timed date+start time (default 30 min duration if end time is omitted; do NOT call if start time is missing) or "
    "(b) an explicit all-day event (is_all_day=true with inclusive start_date and end_date). "
    "STRICT NO-GUESSING RULE: OMIT optional fields (description, location, reminder_minutes, online_meeting) "
    "unless the user EXPLICITLY mentions them. Never invent a location, never paraphrase summary into description, "
    "never add a default reminder, and never enable online_meeting unless explicitly requested.",
    _CALENDAR_EVENT_ITEM_SCHEMA,
    strict=False,
    parse_arguments=_parse_solo_calendar_proposal,
)

CALENDAR_MEETING_PROPOSE = ModelTool(
    CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL,
    "Prepare a confirmation draft to create ONE calendar event on the requester's own main calendar, "
    "optionally inviting organization colleagues via `attendee_names` (pass names directly without calling "
    "search_org_contacts or list_my_calendar_events first; the server resolves names, homonyms, and freebusy). "
    "Call ONLY when the user wants to create a SINGLE event with a clear title and either "
    "(a) a timed date+start time (default 30 min duration if end time is omitted; do NOT call if start time is missing) or "
    "(b) an explicit all-day event (is_all_day=true with inclusive start_date and end_date). "
    "STRICT NO-GUESSING RULE: set unmentioned optional fields to null or omit them.",
    _CALENDAR_MEETING_SCHEMA,
    strict=False,
    parse_arguments=_parse_calendar_proposal,
)


def quoted_calendar_tool(*, meeting_invite_enabled: bool) -> ModelTool:
    """Require an explicit audience decision for a single event drafted from a quote."""
    fields = dict(_CALENDAR_EVENT_ITEM_SCHEMA["properties"])
    scopes = ["organizer_only", "current_group"]
    if meeting_invite_enabled:
        scopes.append("named")
        fields["attendee_names"] = {
            **_CALENDAR_MEETING_SCHEMA["properties"]["attendee_names"],
            "description": "Names of explicitly requested invitees. Required for named, optional for "
                           "current_group when the request adds specific people, omitted for organizer_only.",
        }
    fields["attendee_scope"] = {
        "type": "string", "enum": scopes,
        "description": "Explicit decision about who should attend the event.",
    }

    def parse(arguments) -> ToolProposal:
        if not isinstance(arguments, dict) or not arguments.keys() <= fields.keys():
            raise ValueError("unexpected quoted calendar proposal arguments")
        scope = arguments.get("attendee_scope")
        if scope not in scopes:
            raise ValueError("invalid quoted meeting attendee scope")
        proposal = _parse_calendar_proposal({k: v for k, v in arguments.items() if k != "attendee_scope"})
        if (scope == "named" and not proposal.calendar_attendee_names
                or scope == "organizer_only" and proposal.calendar_attendee_names):
            raise ValueError("attendee names conflict with quoted meeting attendee scope")
        return replace(proposal, calendar_invite_source_group=scope == "current_group")

    return replace(
        CALENDAR_PROPOSE,
        description="Prepare one calendar confirmation from the request and its quoted message.",
        parameters={
            **_CALENDAR_EVENT_ITEM_SCHEMA,
            "properties": fields,
            "required": [*_CALENDAR_EVENT_ITEM_SCHEMA["required"], "attendee_scope"],
        },
        parse_arguments=parse,
    )


_CALENDAR_BATCH_EVENTS_PROPERTY = {
    "type": "array",
    "minItems": 2,
    "maxItems": MAX_BATCH_ITEMS,
    "items": _CALENDAR_EVENT_ITEM_SCHEMA,
    "description": (
        f"OPTIONAL. Use ONLY when creating 2 to {MAX_BATCH_ITEMS} single-person events in one request; "
        "omit top-level event fields when setting `events`."
    ),
}

CALENDAR_PROPOSE_WITH_BATCH = ModelTool(
    CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL,
    "Prepare a confirmation card to create ONE single-person event or a native multi-select card to batch-create "
    f"2 to {MAX_BATCH_ITEMS} single-person events on the requester's own main calendar (no other attendees). "
    "For ONE event: provide `summary` + `is_all_day` + time/date fields and OMIT `events`. "
    "For MULTIPLE events in one message: provide ONLY `events` and OMIT top-level fields. "
    "Default 30 min duration if end time is omitted. STRICT NO-GUESSING RULE for optional fields.",
    {
        "type": "object",
        "properties": {
            **_CALENDAR_EVENT_ITEM_SCHEMA["properties"],
            "events": _CALENDAR_BATCH_EVENTS_PROPERTY,
        },
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_proposal,
)

CALENDAR_MEETING_PROPOSE_WITH_BATCH = ModelTool(
    CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL,
    "Prepare a confirmation card for ONE event (optionally with `attendee_names`; server resolves names & freebusy directly — "
    f"do NOT call search_org_contacts or list_my_calendar_events first) or batch-create 2-{MAX_BATCH_ITEMS} single-person events. "
    "ONE event: top-level `summary`+`is_all_day`+time/date (omit `events`). "
    "MULTIPLE events: ONLY `events`. Default 30m if `end_at` omitted. STRICT NO-GUESSING for optional fields.",
    {
        "type": "object",
        "properties": {
            **_CALENDAR_MEETING_SCHEMA["properties"],
            "events": _CALENDAR_BATCH_EVENTS_PROPERTY,
        },
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_proposal,
)

CALENDAR_BATCH_CREATE = ModelTool(
    CALENDAR_BATCH_CREATE_FUNCTION,
    CALENDAR_BATCH_CREATE_TOOL,
    f"Prepare a native multi-select confirmation card to batch-create 2 to {MAX_BATCH_ITEMS} single-person events "
    "on the requester's own main calendar (no other attendees). Call whenever the user asks to create MULTIPLE "
    "calendar events in one message (e.g. '帮我建两个日程：明天10点评审会、明天14点周会'). "
    "Default 30 min duration if an event's end time is omitted. Follow the same STRICT NO-GUESSING RULE for optional fields.",
    {
        "type": "object",
        "properties": {
            "events": {
                "type": "array",
                "minItems": 2,
                "maxItems": MAX_BATCH_ITEMS,
                "items": _CALENDAR_EVENT_ITEM_SCHEMA,
                "description": f"List of 2 to {MAX_BATCH_ITEMS} single-person calendar events to create",
            },
        },
        "required": ["events"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_batch_create,
)


ALLOWED_CALENDAR_CANCEL_KEYS = frozenset({
    "target_start_date", "target_end_date", "target_summary", "target_start_time",
})
ALLOWED_CALENDAR_UPDATE_KEYS = ALLOWED_CALENDAR_CANCEL_KEYS | frozenset({
    "new_summary", "new_is_all_day", "new_start_at", "new_end_at",
    "new_start_date", "new_end_date", "offset_minutes", "new_location", "new_description",
    "new_online_meeting", "select_one",
})


def _parse_target_selector(arguments) -> dict:
    start_raw, end_raw = arguments.get("target_start_date"), arguments.get("target_end_date")
    if (not isinstance(start_raw, str) or not isinstance(end_raw, str)
            or not DATE_TEXT.fullmatch(start_raw.strip()) or not DATE_TEXT.fullmatch(end_raw.strip())):
        raise ValueError("invalid target calendar date range")
    start_day = date.fromisoformat(start_raw.strip())
    end_day = date.fromisoformat(end_raw.strip())
    if (not 2000 <= start_day.year <= 2100 or not 2000 <= end_day.year <= 2100
            or start_day > end_day or (end_day - start_day).days >= MAX_CALENDAR_DAYS):
        raise ValueError("target calendar date range out of bounds")
    selector = {
        "target_start_date": start_day.isoformat(),
        "target_end_date": end_day.isoformat(),
    }
    if arguments.get("target_summary") not in (None, ""):
        summary = arguments["target_summary"]
        if (not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > 120
                or not all(ch.isprintable() for ch in summary.strip())):
            raise ValueError("invalid target calendar summary")
        selector["target_summary"] = summary.strip()
    if arguments.get("target_start_time") not in (None, ""):
        hm = arguments["target_start_time"]
        if not isinstance(hm, str) or not TIME_HM.fullmatch(hm.strip()):
            raise ValueError("invalid target_start_time")
        selector["target_start_time"] = hm.strip()
    return selector


def _parse_calendar_cancel(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(ALLOWED_CALENDAR_CANCEL_KEYS):
        raise ValueError("unexpected calendar cancel arguments")
    selector = _parse_target_selector(arguments)
    return ToolProposal(CALENDAR_CANCEL_TOOL, calendar_modify={"action": "delete", **selector})


def _parse_calendar_update(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(ALLOWED_CALENDAR_UPDATE_KEYS):
        raise ValueError("unexpected calendar update arguments")
    selector = _parse_target_selector(arguments)
    changes: dict = {}
    if "select_one" in arguments:
        if type(arguments["select_one"]) is not bool:
            raise ValueError("invalid select_one")
        selector["select_one"] = arguments["select_one"]
    if arguments.get("new_summary") not in (None, ""):
        s = arguments["new_summary"]
        if not isinstance(s, str) or not s.strip() or len(s.strip()) > 120 or not all(ch.isprintable() for ch in s.strip()):
            raise ValueError("invalid new_summary")
        changes["new_summary"] = s.strip()
    if arguments.get("new_location") not in (None, ""):
        loc = arguments["new_location"]
        if not isinstance(loc, str) or not loc.strip() or len(loc.strip()) > 120 or not all(ch.isprintable() for ch in loc.strip()):
            raise ValueError("invalid new_location")
        changes["new_location"] = loc.strip()
    if arguments.get("new_description") not in (None, ""):
        desc = arguments["new_description"]
        if not isinstance(desc, str) or not desc.strip() or len(desc.strip()) > 1000 or not all(ch.isprintable() or ch == "\n" for ch in desc):
            raise ValueError("invalid new_description")
        changes["new_description"] = desc.strip()
    if arguments.get("new_online_meeting") is not None:
        if type(arguments["new_online_meeting"]) is not bool:
            raise ValueError("invalid new_online_meeting")
        if arguments["new_online_meeting"] is True:
            changes["new_online_meeting"] = True

    offset = arguments.get("offset_minutes")
    if offset is not None:
        if type(offset) is not int or offset == 0 or not -MAX_OFFSET_MINUTES <= offset <= MAX_OFFSET_MINUTES:
            raise ValueError("invalid offset_minutes")

    new_all_day = arguments.get("new_is_all_day")
    if new_all_day is not None and type(new_all_day) is not bool:
        raise ValueError("invalid new_is_all_day")
    has_timed = any(arguments.get(k) not in (None, "") for k in ("new_start_at", "new_end_at"))
    has_dates = any(arguments.get(k) not in (None, "") for k in ("new_start_date", "new_end_date"))
    if offset is not None and (has_timed or has_dates or new_all_day is not None):
        raise ValueError("cannot combine offset_minutes with explicit time/date update fields")
    if has_timed and has_dates:
        raise ValueError("cannot specify both timed and all-day update fields")
    if offset is not None:
        changes["offset_minutes"] = offset
    elif new_all_day is True or has_dates:
        if has_timed or new_all_day is False:
            raise ValueError("inconsistent all-day update fields")
        sd, ed = arguments.get("new_start_date"), arguments.get("new_end_date")
        if (not isinstance(sd, str) or not isinstance(ed, str)
                or not DATE_TEXT.fullmatch(sd.strip()) or not DATE_TEXT.fullmatch(ed.strip())):
            raise ValueError("invalid all-day update dates")
        start_day, end_inclusive = date.fromisoformat(sd.strip()), date.fromisoformat(ed.strip())
        if start_day > end_inclusive or (end_inclusive - start_day).days >= MAX_ALL_DAY_SPAN:
            raise ValueError("all-day update span out of bounds")
        changes["new_is_all_day"] = True
        changes["new_start_date"] = start_day.isoformat()
        changes["new_end_date"] = (end_inclusive + timedelta(days=1)).isoformat()
    elif has_timed:
        ns, ne = arguments.get("new_start_at"), arguments.get("new_end_at")
        if not isinstance(ns, str) or not TIMESTAMP.fullmatch(ns.strip()):
            raise ValueError("invalid new_start_at")
        changes["new_is_all_day"] = False
        changes["new_start_at"] = ns.strip()
        if ne not in (None, ""):
            if not isinstance(ne, str) or not TIMESTAMP.fullmatch(ne.strip()):
                raise ValueError("invalid new_end_at")
            if datetime.fromisoformat(ns.strip()) >= datetime.fromisoformat(ne.strip()):
                raise ValueError("new_end_at must be after new_start_at")
            changes["new_end_at"] = ne.strip()
    elif new_all_day is False:
        raise ValueError("new_is_all_day=false requires new_start_at")

    if not changes:
        raise ValueError("calendar update requires at least one changed field")
    return ToolProposal(CALENDAR_UPDATE_TOOL, calendar_modify={"action": "update", **selector, **changes})


CALENDAR_UPDATE = ModelTool(
    CALENDAR_UPDATE_FUNCTION,
    CALENDAR_UPDATE_TOOL,
    "DIRECTLY prepare a confirmation or multi-select batch card to modify one or multiple existing events on the "
    "requester's own main calendar, including time changes to nonrecurring meetings organized by the requester. "
    "The server automatically looks up matching events and lets the user pick/check "
    "them if multiple match. NEVER call list_my_calendar_events first. Use whenever the user asks to reschedule, shift, "
    "move, rename, or batch-update location/time/description of existing event(s), EVEN IF the user only gives a date or "
    "generic word like '会议'/'日程' without an exact title (omit target_summary in that case). Provide ONLY the fields "
    "the user explicitly wants to change. Use offset_minutes for relative time shifts (e.g. '都延后1小时' -> offset_minutes=60, "
    "'提前30分钟' -> offset_minutes=-30). If the user gives a new absolute start time without an end time, provide new_start_at "
    "and omit new_end_at so the server preserves the original duration.",
    {
        "type": "object",
        "properties": {
            "target_start_date": {"type": "string", "description": "Inclusive Beijing date YYYY-MM-DD to search existing event(s)"},
            "target_end_date": {"type": "string", "description": "Inclusive Beijing date YYYY-MM-DD (same as target_start_date for a single day)"},
            "target_summary": {"type": "string", "description": "OPTIONAL. Specific title or distinctive keyword of the existing event; OMIT if the user says generic '会议'/'日程'/'所有日程'"},
            "target_start_time": {"type": "string", "description": "OPTIONAL. Original Beijing start time HH:MM if mentioned by the user to disambiguate"},
            "select_one": {"type": "boolean", "description": "Set true if the user asks to change one specific event. If ambiguous, selection will precede final confirmation."},
            "new_summary": {"type": "string", "description": "OPTIONAL. New title ONLY if the user explicitly asks to rename the event"},
            "new_is_all_day": {"type": "boolean", "description": "OPTIONAL. Set true ONLY if changing to an all-day event"},
            "new_start_at": {"type": "string", "description": "OPTIONAL. New absolute start datetime ISO 8601 with +08:00 offset, e.g. 2026-12-04T15:00:00+08:00"},
            "new_end_at": {"type": "string", "description": "OPTIONAL. New absolute end datetime ISO 8601 with +08:00 offset; omit to keep original duration"},
            "new_start_date": {"type": "string", "description": "OPTIONAL. New inclusive all-day start date YYYY-MM-DD (when new_is_all_day=true)"},
            "new_end_date": {"type": "string", "description": "OPTIONAL. New inclusive all-day end date YYYY-MM-DD (when new_is_all_day=true)"},
            "offset_minutes": {"type": "integer", "description": "OPTIONAL. Relative time shift in minutes for timed event(s) (positive=later e.g. 60 for 延后1小时, negative=earlier e.g. -30 for 提前30分钟). Do not combine with new_start_at/new_start_date."},
            "new_location": {"type": "string", "description": "OPTIONAL. New location ONLY if explicitly requested"},
            "new_description": {"type": "string", "description": "OPTIONAL. New description ONLY if explicitly requested"},
            "new_online_meeting": {
                "type": "boolean",
                "description": "OPTIONAL. Set true ONLY if user explicitly asks to enable/convert to a DingTalk video meeting",
            },
        },
        "required": ["target_start_date", "target_end_date"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_update,
)


CALENDAR_CANCEL = ModelTool(
    CALENDAR_CANCEL_FUNCTION,
    CALENDAR_CANCEL_TOOL,
    "DIRECTLY prepare a confirmation or multi-select batch card to cancel/delete one or multiple events on the requester's "
    "own main calendar, including nonrecurring meetings organized by the requester. The server automatically looks up "
    "matching events and lets the user check items if multiple match. NEVER call list_my_calendar_events first. Use whenever "
    "the user asks to cancel, delete, or batch-cancel "
    "existing calendar event(s), EVEN IF the user only specifies a date or generic word like '明天的会议'/'批量取消明天的日程' "
    "without an exact title (omit target_summary when no specific title is given).",
    {
        "type": "object",
        "properties": {
            "target_start_date": {"type": "string", "description": "Inclusive Beijing date YYYY-MM-DD to search existing event(s)"},
            "target_end_date": {"type": "string", "description": "Inclusive Beijing date YYYY-MM-DD (same as target_start_date for a single day)"},
            "target_summary": {"type": "string", "description": "OPTIONAL. Specific title or distinctive keyword of the existing event; OMIT if the user says generic '会议'/'日程'/'所有日程'"},
            "target_start_time": {"type": "string", "description": "OPTIONAL. Original Beijing start time HH:MM if mentioned by the user to disambiguate"},
        },
        "required": ["target_start_date", "target_end_date"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_cancel,
)


def _parse_calendar_manage(arguments) -> ToolProposal:
    if not isinstance(arguments, dict):
        raise ValueError("unexpected calendar manage arguments")
    action = arguments.get("action")
    if action not in ("update", "cancel", "add_attendees", "remove_attendees"):
        raise ValueError("invalid calendar manage action")
    previous = arguments.get("previous_calendar", False)
    if type(previous) is not bool:
        raise ValueError("invalid calendar reference")
    rest = {k: v for k, v in arguments.items() if k not in ("action", "previous_calendar")}
    if action in ("add_attendees", "remove_attendees"):
        if not set(rest).issubset(ALLOWED_CALENDAR_CANCEL_KEYS | {"attendee_names", "select_one"}):
            raise ValueError("participant changes cannot include event edits")
        names = parse_people_names(rest.pop("attendee_names", None), max_people=MAX_ATTENDEES)
        if not names or rest.pop("select_one", True) is not True:
            raise ValueError("participant changes require people and a single event")
        return ToolProposal(
            CALENDAR_UPDATE_TOOL, calendar_modify={"action": action, **_parse_target_selector(rest), "select_one": True},
            calendar_attendee_names=names, previous_calendar=previous,
        )
    proposal = _parse_calendar_cancel(rest) if action == "cancel" else _parse_calendar_update(rest)
    return replace(proposal, previous_calendar=previous)


_CALENDAR_MANAGE_BASE = ModelTool(
    CALENDAR_MANAGE_FUNCTION,
    CALENDAR_MANAGE_TOOL,
    "DIRECTLY prepare a confirmation or multi-select batch card to update (action='update') or cancel/delete "
    "(action='cancel') one or multiple existing events on the requester's main calendar (including nonrecurring "
    "meetings organized by the requester). NEVER call list_my_calendar_events first — the server finds matches and "
    "shows a selectable card if multiple match. Omit target_summary for generic phrases like '明天的会议'/'所有日程'. "
    "For action='update', provide ONLY the changed field(s): use offset_minutes for relative shifts (+60 延后1小时, "
    "-30 提前30分钟), new_start_at without new_end_at to keep original duration, or new_online_meeting=true to "
    "convert an existing event/meeting to a DingTalk video meeting. "
    "For action='cancel', omit all new_* and offset_minutes fields.",
    {
        "type": "object",
        "properties": {
            "previous_calendar": {"type": "boolean", "description": "True only for an explicit reference to the previous calendar result. Server pins matching events."},
            "action": {
                "type": "string",
                "enum": ["update", "cancel"],
                "description": "'update' to reschedule/modify event(s), or 'cancel' to cancel/delete event(s).",
            },
            **CALENDAR_UPDATE.parameters["properties"],
        },
        "required": ["action", "target_start_date", "target_end_date"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_manage,
)

def _parse_calendar_manage_without_participants(arguments):
    if not isinstance(arguments, dict) or arguments.get("action") not in ("update", "cancel"):
        raise ValueError("invalid calendar manage action")
    return _parse_calendar_manage(arguments)


def calendar_manage_tool(participants_enabled: bool) -> ModelTool:
    if not participants_enabled:
        return replace(_CALENDAR_MANAGE_BASE, parse_arguments=_parse_calendar_manage_without_participants)
    properties = dict(_CALENDAR_MANAGE_BASE.parameters["properties"])
    properties["action"] = {
        "type": "string", "enum": ["update", "cancel", "add_attendees", "remove_attendees"],
        "description": "Choose update/cancel or append/remove specified attendees on one existing meeting.",
    }
    properties["attendee_names"] = {
        "type": "array", "items": {"type": "string"}, "maxItems": MAX_ATTENDEES,
        "description": "Names of people explicitly requested to add or remove; never raw provider IDs.",
    }
    return replace(
        _CALENDAR_MANAGE_BASE,
        description=_CALENDAR_MANAGE_BASE.description + " For action='add_attendees' or 'remove_attendees', specify one existing event and attendee_names. Do not combine with other changes.",
        parameters={**_CALENDAR_MANAGE_BASE.parameters, "properties": properties},
    )


CALENDAR_MANAGE = calendar_manage_tool(True)
