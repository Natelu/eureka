"""Bounded Chat Completions tool selection for the opt-in read-only pilot."""
import json
import os
from urllib.parse import urlsplit

import requests

from eureka.tools.gateway import SELF_PROFILE_TOOL

FUNCTION = "check_my_directory_permission"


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

    def select_tool(self, question):
        try:
            response = requests.post(
                self._url, headers={"Authorization": f"Bearer {self._key}"},
                allow_redirects=False, timeout=(3, 8), json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content":
                         "Only select the tool for checking the requester's own DingTalk directory permission. "
                         "For requests about another person, other resources, or actions, do not call any tool. "
                         "Do not answer with personal information."},
                        {"role": "user", "content": question},
                    ],
                    "tools": [{"type": "function", "function": {
                        "name": FUNCTION, "description": "Verify access to the current employee's own directory data",
                        "strict": True, "parameters": {"type": "object", "properties": {},
                                                        "required": [], "additionalProperties": False},
                    }}],
                    "tool_choice": "auto", "parallel_tool_calls": False,
                    "max_completion_tokens": 256, "store": False,
                },
            )
            if response.status_code == 200:
                return parse_tool_choice(response.json())
        except (requests.RequestException, ValueError):
            pass
        raise PlanningFailed("model tool selection unavailable")


def parse_tool_choice(body):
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
        if function["name"] != FUNCTION or json.loads(function["arguments"]) != {}:
            raise ValueError
        return SELF_PROFILE_TOOL
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanningFailed("invalid model tool proposal") from None
