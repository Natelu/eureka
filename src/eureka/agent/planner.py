"""Bounded Chat Completions tool selection for the opt-in read-only pilot."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import os
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from eureka.integrations.dingtalk.todo import (
    ALLOWED_PRIORITIES, ALLOWED_REQUEST_KEYS, parse_todo_request, serialize_todo_request,
)
from eureka.tasks.calendar_request import (
    MAX_ALL_DAY_SPAN, MAX_REMINDER_MINUTES, parse_calendar_request, serialize_calendar_request,
)
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, MAX_CALENDAR_DAYS, SELF_PROFILE_TOOL, TODO_LIST_TOOL,
)

FUNCTION = "check_my_directory_permission"
CALENDAR_FUNCTION = "list_my_calendar_today"
CALENDAR_RANGE_FUNCTION = "list_my_calendar_events"
CALENDAR_PROPOSE_FUNCTION = "propose_my_calendar_event"
TODO_LIST_FUNCTION = "list_my_todos"
TODO_PROPOSE_FUNCTION = "propose_my_todo"
CALENDAR_PROPOSE_TOOL = "workplace.calendar.propose_event"
TODO_PROPOSE_TOOL = "workplace.todo.propose_task"
CALENDAR_ZONE = ZoneInfo("Asia/Shanghai")
DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TODO_STATUS_FILTER = {"undone": False, "done": True, "all": None}


class PlanningFailed(Exception):
    """The model could not produce a validated tool proposal."""


@dataclass(frozen=True)
class ToolProposal:
    tool_id: str
    start_date: date | None = None
    end_date: date | None = None
    calendar_request: str | None = None
    todo_subject: str | None = None
    todo_is_done: bool | None = None


class ChatPlanner:
    def __init__(self, url, model, key):
        address = urlsplit(url)
        if (address.scheme != "https" or not address.hostname or address.username is not None
                or address.password is not None or address.query or address.fragment
                or not address.path.endswith("/chat/completions")):
            raise ValueError("invalid model endpoint")
        if not model.strip() or not key.strip():
            raise ValueError("model name and credential are required")
        self._url = url
        self._model = model
        self._key = key

    @classmethod
    def from_env(cls):
        return cls(os.environ["MODEL_CHAT_COMPLETIONS_URL"], os.environ["MODEL_NAME"],
                   os.environ["MODEL_API_KEY"])

    def select_tool(self, question, *, calendar_enabled=False):
        proposal = self.plan_tool(question, calendar_enabled=calendar_enabled)
        return proposal.tool_id if proposal is not None else None

    def plan_tool(self, question, *, calendar_enabled=False, calendar_write_enabled=False,
                  todo_read_enabled=False, todo_write_enabled=False, today: date | None = None,
                  now: datetime | None = None) -> ToolProposal | None:
        current_dt = now.astimezone(CALENDAR_ZONE) if isinstance(now, datetime) else datetime.now(CALENDAR_ZONE)
        reference_day = today if type(today) is date else current_dt.date()
        time_note = (
            f"Current Beijing date (Asia/Shanghai): {reference_day.isoformat()} ({WEEKDAYS[reference_day.weekday()]})"
            if type(today) is date
            else f"Current Beijing time (Asia/Shanghai): {current_dt.replace(microsecond=0).isoformat()} "
                 f"({WEEKDAYS[reference_day.weekday()]})"
        )
        tool_schemas = [_function_schema(
            FUNCTION, "Verify access to the current employee's own directory data",
            {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        )]
        allowed_tools = {FUNCTION: SELF_PROFILE_TOOL}
        if calendar_enabled:
            tool_schemas.append(_function_schema(
                CALENDAR_RANGE_FUNCTION,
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
            ))
            allowed_tools[CALENDAR_RANGE_FUNCTION] = CALENDAR_RANGE_TOOL
            allowed_tools[CALENDAR_FUNCTION] = CALENDAR_TODAY_TOOL
        if calendar_write_enabled:
            tool_schemas.append(_function_schema(
                CALENDAR_PROPOSE_FUNCTION,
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
            ))
            allowed_tools[CALENDAR_PROPOSE_FUNCTION] = CALENDAR_PROPOSE_TOOL
        if todo_read_enabled:
            tool_schemas.append(_function_schema(
                TODO_LIST_FUNCTION,
                "List the requester's own DingTalk organization todo tasks. "
                "Use status='undone' by default when the user asks what todos they have; "
                "use 'done' for completed todos, or 'all' if they explicitly ask for both done and undone.",
                {
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["undone", "done", "all"],
                            "description": "Completion filter: 'undone', 'done', or 'all'.",
                        },
                    },
                    "required": ["status"],
                    "additionalProperties": False,
                },
            ))
            allowed_tools[TODO_LIST_FUNCTION] = TODO_LIST_TOOL
        if todo_write_enabled:
            tool_schemas.append(_function_schema(
                TODO_PROPOSE_FUNCTION,
                "Prepare a confirmation draft to create a personal todo assigned ONLY to the requester "
                "(no other executors or participants). Call ONLY when the user gives a clear task title "
                "and does not ask to assign or involve other people. "
                "STRICT NO-GUESSING RULE: OMIT optional fields (description, due_time, priority) unless the user "
                "EXPLICITLY mentions them. Never copy or paraphrase subject into description, never invent a due_time, "
                "and never set priority unless the user explicitly states a priority/urgency level.",
                {
                    "type": "object",
                    "properties": {
                        "subject": {"type": "string", "description": "Concise single-line personal todo title (1-120 chars)"},
                        "description": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly provides extra notes/details beyond the title; otherwise OMIT."},
                        "due_time": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly mentions a deadline/due date or time: ISO 8601 datetime with +08:00 offset, e.g. 2026-12-03T17:00:00+08:00 (use 23:59:00+08:00 only when a date is given without a specific clock time). Otherwise OMIT."},
                        "priority": {"type": "integer", "enum": sorted(ALLOWED_PRIORITIES), "description": "OPTIONAL. Fill ONLY if user explicitly mentions priority/urgency: 10 (low/较低), 20 (normal/普通), 30 (high/urgent/较高/紧急), 40 (very urgent/非常紧急). Otherwise OMIT."},
                    },
                    "required": ["subject"],
                    "additionalProperties": False,
                },
                strict=False,
            ))
            allowed_tools[TODO_PROPOSE_FUNCTION] = TODO_PROPOSE_TOOL
        write_rule = (
            "Write-proposal tools only generate a confirmation draft and never execute directly; "
            "do not call them when inviting/assigning other people or when required time/title is missing. "
            if (calendar_write_enabled or todo_write_enabled)
            else "For write actions, do not call any tool. "
        )
        system_prompt = (
            "Select an available tool for the requester's own DingTalk data. "
            f"{time_note}. "
            f"{write_rule}"
            "For requests about another person or other resources, do not call any tool. "
            "Do not answer with personal information."
        )
        try:
            response = requests.post(
                self._url, headers={"Authorization": f"Bearer {self._key}"},
                allow_redirects=False, timeout=(3, 8), json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": question},
                    ],
                    "tools": tool_schemas,
                    "tool_choice": "auto", "parallel_tool_calls": False,
                    "max_completion_tokens": 256, "store": False,
                },
            )
            if response.status_code == 200:
                return parse_tool_proposal(response.json(), allowed_tools)
        except (requests.RequestException, ValueError):
            pass
        raise PlanningFailed("model tool selection unavailable")


def _function_schema(name, description, parameters, *, strict=True):
    fn = {"name": name, "description": description, "parameters": parameters}
    if strict:
        fn["strict"] = True
    return {"type": "function", "function": fn}


def _parse_calendar_dates(arguments):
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
    return start_day, end_day


ALLOWED_CALENDAR_PROPOSE_KEYS = frozenset({
    "summary", "is_all_day", "start_at", "end_at", "start_date", "end_date",
    "location", "description", "reminder_minutes", "online_meeting",
})


def _parse_calendar_proposal(arguments) -> str:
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
        return request_text
    return serialize_calendar_request(payload)


def _parse_todo_list_args(arguments) -> bool | None:
    if not isinstance(arguments, dict) or set(arguments.keys()) != {"status"}:
        raise ValueError("unexpected todo list arguments")
    status = arguments["status"]
    if not isinstance(status, str) or status not in TODO_STATUS_FILTER:
        raise ValueError("invalid todo list status")
    return TODO_STATUS_FILTER[status]


def _parse_todo_proposal(arguments) -> str:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(ALLOWED_REQUEST_KEYS):
        raise ValueError("unexpected todo proposal arguments")
    subject = arguments.get("subject")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("invalid todo subject")
    payload: dict = {"subject": subject.strip()}
    if arguments.get("description") not in (None, ""):
        desc = arguments["description"]
        if not isinstance(desc, str) or not desc.strip():
            raise ValueError("invalid todo description")
        payload["description"] = desc.strip()
    if arguments.get("due_time") not in (None, ""):
        due = arguments["due_time"]
        if isinstance(due, str):
            due = due.strip()
        payload["due_time"] = due
    if arguments.get("priority") is not None:
        prio = arguments["priority"]
        if type(prio) is not int or prio not in ALLOWED_PRIORITIES:
            raise ValueError("invalid todo priority")
        payload["priority"] = prio
    normalized = parse_todo_request(serialize_todo_request(payload))
    return serialize_todo_request(normalized)


def parse_tool_proposal(body, allowed_tools=None) -> ToolProposal | None:
    if allowed_tools is None:
        allowed_tools = {FUNCTION: SELF_PROFILE_TOOL}
    try:
        choice, = body["choices"]
        message = choice["message"]
        calls = message.get("tool_calls", [])
        if choice["finish_reason"] == "stop" and not calls:
            return None
        call, = calls
        if choice["finish_reason"] != "tool_calls" or call["type"] != "function":
            raise ValueError
        function = call["function"]
        name = function["name"]
        if name not in allowed_tools:
            raise ValueError
        arguments = json.loads(function["arguments"])
        tool_id = allowed_tools[name]
        if tool_id == CALENDAR_RANGE_TOOL:
            start_day, end_day = _parse_calendar_dates(arguments)
            return ToolProposal(tool_id, start_day, end_day)
        if tool_id == CALENDAR_PROPOSE_TOOL:
            return ToolProposal(tool_id, calendar_request=_parse_calendar_proposal(arguments))
        if tool_id == TODO_LIST_TOOL:
            return ToolProposal(tool_id, todo_is_done=_parse_todo_list_args(arguments))
        if tool_id == TODO_PROPOSE_TOOL:
            return ToolProposal(tool_id, todo_subject=_parse_todo_proposal(arguments))
        if arguments != {}:
            raise ValueError
        return ToolProposal(tool_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanningFailed("invalid model tool proposal") from None


def parse_tool_choice(body, allowed_tools=None):
    proposal = parse_tool_proposal(body, allowed_tools)
    return proposal.tool_id if proposal is not None else None
