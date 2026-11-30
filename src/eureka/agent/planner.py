"""Bounded Chat Completions tool selection for the opt-in read-only pilot."""
import json
import os
from urllib.parse import urlsplit

import requests

from eureka.tools.gateway import CALENDAR_TODAY_TOOL, SELF_PROFILE_TOOL

FUNCTION = "check_my_directory_permission"
CALENDAR_FUNCTION = "list_my_calendar_today"


class PlanningFailed(Exception):
    """The model could not produce a validated tool proposal."""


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
        tools = {FUNCTION: ("Verify access to the current employee's own directory data", SELF_PROFILE_TOOL)}
        if calendar_enabled:
            tools[CALENDAR_FUNCTION] = ("List today's events in the current employee's main calendar",
                                        CALENDAR_TODAY_TOOL)
        try:
            response = requests.post(
                self._url, headers={"Authorization": f"Bearer {self._key}"},
                allow_redirects=False, timeout=(3, 8), json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content":
                         "Select an available read-only tool for the requester's own DingTalk data. "
                         "For requests about another person, other resources, or actions, do not call any tool. "
                         "Do not answer with personal information."},
                        {"role": "user", "content": question},
                    ],
                    "tools": [{"type": "function", "function": {
                        "name": name, "description": description,
                        "strict": True, "parameters": {"type": "object", "properties": {},
                                                        "required": [], "additionalProperties": False},
                    }} for name, (description, _) in tools.items()],
                    "tool_choice": "auto", "parallel_tool_calls": False,
                    "max_completion_tokens": 256, "store": False,
                },
            )
            if response.status_code == 200:
                return parse_tool_choice(response.json(), {name: tool for name, (_, tool) in tools.items()})
        except (requests.RequestException, ValueError):
            pass
        raise PlanningFailed("model tool selection unavailable")


def parse_tool_choice(body, allowed_tools=None):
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
        if function["name"] not in allowed_tools or json.loads(function["arguments"]) != {}:
            raise ValueError
        return allowed_tools[function["name"]]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanningFailed("invalid model tool proposal") from None
