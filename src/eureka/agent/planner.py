"""Bounded Chat Completions tool selection for the opt-in read-only pilot."""
from dataclasses import dataclass
from datetime import date, datetime
import json
import os
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from eureka.tools.gateway import CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, MAX_CALENDAR_DAYS, SELF_PROFILE_TOOL

FUNCTION = "check_my_directory_permission"
CALENDAR_FUNCTION = "list_my_calendar_today"
CALENDAR_RANGE_FUNCTION = "list_my_calendar_events"
CALENDAR_ZONE = ZoneInfo("Asia/Shanghai")
DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class PlanningFailed(Exception):
    """The model could not produce a validated tool proposal."""


@dataclass(frozen=True)
class ToolProposal:
    tool_id: str
    start_date: date | None = None
    end_date: date | None = None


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

    def plan_tool(self, question, *, calendar_enabled=False, today: date | None = None) -> ToolProposal | None:
        reference_day = today if type(today) is date else datetime.now(CALENDAR_ZONE).date()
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
        system_prompt = (
            "Select an available read-only tool for the requester's own DingTalk data. "
            f"Current Beijing date (Asia/Shanghai): {reference_day.isoformat()} ({WEEKDAYS[reference_day.weekday()]}). "
            "For requests about another person, other resources, or write actions, do not call any tool. "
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


def _function_schema(name, description, parameters):
    return {"type": "function", "function": {
        "name": name, "description": description, "strict": True, "parameters": parameters,
    }}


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
        if arguments != {}:
            raise ValueError
        return ToolProposal(tool_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanningFailed("invalid model tool proposal") from None


def parse_tool_choice(body, allowed_tools=None):
    proposal = parse_tool_proposal(body, allowed_tools)
    return proposal.tool_id if proposal is not None else None
