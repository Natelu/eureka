"""Model-facing tools for reading and proposing changes to the employee's calendar."""

from datetime import date, timedelta
import re

from eureka.tasks.calendar_request import (
    MAX_ALL_DAY_SPAN, MAX_REMINDER_MINUTES, parse_calendar_request, serialize_calendar_request,
)
from eureka.tools.gateway import CALENDAR_RANGE_TOOL, MAX_CALENDAR_DAYS
from eureka.tools.proposals import ModelTool, ToolProposal


CALENDAR_FUNCTION = "list_my_calendar_today"
CALENDAR_RANGE_FUNCTION = "list_my_calendar_events"
CALENDAR_PROPOSE_FUNCTION = "propose_my_calendar_event"
CALENDAR_PROPOSE_TOOL = "workplace.calendar.propose_event"
DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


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
    "List events in the current employee's main calendar for an inclusive Beijing date range "
    f"(YYYY-MM-DD, up to {MAX_CALENDAR_DAYS} days). Use the same start_date and end_date for a single day.",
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


def _parse_calendar_proposal(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(ALLOWED_CALENDAR_PROPOSE_KEYS):
        raise ValueError("unexpected calendar proposal arguments")
    summary = arguments.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("invalid calendar summary")
    summary = summary.strip()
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
        start_at, end_at = arguments.get("start_at"), arguments.get("end_at")
        if not isinstance(start_at, str) or not isinstance(end_at, str):
            raise ValueError("invalid calendar proposal times")
        start_at, end_at = start_at.strip(), end_at.strip()
        if any(any(ch.isspace() for ch in value) for value in (start_at, end_at)):
            raise ValueError("invalid calendar proposal times")
        payload.update({"start": start_at, "end": end_at, "time_zone": "Asia/Shanghai"})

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
        return ToolProposal(CALENDAR_PROPOSE_TOOL, calendar_request=request_text)
    return ToolProposal(CALENDAR_PROPOSE_TOOL, calendar_request=serialize_calendar_request(payload))


CALENDAR_PROPOSE = ModelTool(
    CALENDAR_PROPOSE_FUNCTION,
    CALENDAR_PROPOSE_TOOL,
    "Prepare a confirmation draft to create a single-person event on the requester's own main calendar "
    "(no other attendees). Call ONLY when the user gives a clear title and either (a) a timed date+start time "
    "(default 30 min duration if end time is omitted; do NOT call if start time is missing) or "
    "(b) an explicit all-day event (is_all_day=true with inclusive start_date and end_date). "
    "STRICT NO-GUESSING RULE: OMIT optional fields (description, location, reminder_minutes, online_meeting) "
    "unless the user EXPLICITLY mentions them. Never invent a location, never paraphrase summary into description, "
    "never add a default reminder, and never enable online_meeting unless explicitly requested.",
    {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "Concise single-line event title (1-120 chars)"},
            "is_all_day": {"type": "boolean", "description": "Set true ONLY if the user explicitly asks for an all-day event; otherwise false"},
            "start_at": {"type": "string", "description": "Required when is_all_day=false: start datetime ISO 8601 with +08:00 offset, e.g. 2026-12-02T10:00:00+08:00. Omit when is_all_day=true."},
            "end_at": {"type": "string", "description": "Required when is_all_day=false: end datetime ISO 8601 with +08:00 offset, after start_at. Omit when is_all_day=true."},
            "start_date": {"type": "string", "description": "Required when is_all_day=true: inclusive start date YYYY-MM-DD. Omit when is_all_day=false."},
            "end_date": {"type": "string", "description": "Required when is_all_day=true: inclusive end date YYYY-MM-DD (same as start_date for one day). Omit when is_all_day=false."},
            "location": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly specifies a place/room/address; otherwise OMIT."},
            "description": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly provides agenda/notes/description; otherwise OMIT."},
            "reminder_minutes": {"type": "integer", "description": f"OPTIONAL. Fill ONLY if user explicitly requests a reminder (0-{MAX_REMINDER_MINUTES} minutes before start); otherwise OMIT."},
            "online_meeting": {"type": "boolean", "description": "OPTIONAL. Set true ONLY if user explicitly asks for a DingTalk video/online meeting; otherwise OMIT."},
        },
        "required": ["summary", "is_all_day"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_calendar_proposal,
)
