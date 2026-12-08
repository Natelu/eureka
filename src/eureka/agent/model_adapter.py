"""Multi-turn Chat Completions adapter for the controlled Agent Loop (DeepSeek-compatible).

The adapter is the only component that talks to the model provider. It never sees office
credentials: it receives already-sanitized messages and returns structured intents
(`content`, `reasoning_content`, `tool_calls`). DeepSeek thinking mode requires every
historical assistant message that carried `tool_calls` to send its `reasoning_content`
back, so the adapter treats it as a first-class field and echoes it whenever the
provider returned it (an empty string included).
"""
from dataclasses import dataclass, field
import json
import os
from urllib.parse import urlsplit

import requests

MAX_TOOL_CALLS_PER_TURN = 4
MAX_TOOL_NAME_CHARS = 64
MAX_TOOL_ARGUMENT_CHARS = 4000
DEFAULT_MAX_TOKENS = 4096


class ModelUnavailable(Exception):
    """The provider call failed or returned an unusable payload."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str = field(repr=False)

    def parsed_arguments(self) -> dict:
        try:
            value = json.loads(self.arguments) if self.arguments.strip() else {}
        except ValueError:
            raise ValueError("tool arguments are not valid JSON") from None
        if not isinstance(value, dict):
            raise ValueError("tool arguments must be a JSON object")
        return value


@dataclass(frozen=True)
class ModelTurn:
    content: str = field(default="", repr=False)
    reasoning_content: str | None = field(default=None, repr=False)
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""
    dropped_tool_calls: int = 0


def validate_endpoint(url: str, model: str, key: str) -> None:
    address = urlsplit(url)
    if (address.scheme != "https" or not address.hostname or address.username is not None
            or address.password is not None or address.query or address.fragment
            or not address.path.endswith("/chat/completions")):
        raise ValueError("invalid model endpoint")
    if not isinstance(model, str) or not model.strip() or not isinstance(key, str) or not key.strip():
        raise ValueError("model name and credential are required")


def assistant_message(turn: ModelTurn) -> dict:
    """Serialize a model turn back into history, preserving DeepSeek `reasoning_content`."""
    message: dict = {"role": "assistant", "content": turn.content or ""}
    if turn.tool_calls:
        message["tool_calls"] = [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in turn.tool_calls
        ]
        # DeepSeek thinking mode rejects tool-call history without its reasoning; echo what we received.
        if turn.reasoning_content is not None:
            message["reasoning_content"] = turn.reasoning_content
    return message


def parse_turn(body) -> ModelTurn:
    try:
        choice = body["choices"][0]
        message = choice["message"]
        finish_reason = choice.get("finish_reason") or ""
        content = message.get("content") or ""
        reasoning = message.get("reasoning_content")
        if not isinstance(content, str) or (reasoning is not None and not isinstance(reasoning, str)):
            raise ValueError
        raw_calls = message.get("tool_calls") or []
        if not isinstance(raw_calls, list):
            raise ValueError
        calls: list[ToolCall] = []
        for index, raw in enumerate(raw_calls):
            if not isinstance(raw, dict) or raw.get("type", "function") != "function":
                raise ValueError
            function = raw["function"]
            name = function["name"]
            arguments = function.get("arguments") or "{}"
            if (not isinstance(name, str) or not name or len(name) > MAX_TOOL_NAME_CHARS
                    or not isinstance(arguments, str) or len(arguments) > MAX_TOOL_ARGUMENT_CHARS):
                raise ValueError
            call_id = raw.get("id")
            if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 128:
                call_id = f"call_{index}"
            calls.append(ToolCall(call_id, name, arguments))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise ModelUnavailable("invalid model response") from None
    kept = tuple(calls[:MAX_TOOL_CALLS_PER_TURN])
    return ModelTurn(content, reasoning, kept, finish_reason, dropped_tool_calls=len(calls) - len(kept))


class ChatCompletionsAdapter:
    def __init__(self, url: str, model: str, key: str, *, max_tokens: int = DEFAULT_MAX_TOKENS):
        validate_endpoint(url, model, key)
        self._url = url
        self._model = model
        self._key = key
        self._max_tokens = max_tokens

    @classmethod
    def from_env(cls):
        return cls(os.environ["MODEL_CHAT_COMPLETIONS_URL"], os.environ["MODEL_NAME"],
                   os.environ["MODEL_API_KEY"])

    def complete(self, messages: list[dict], tools: list[dict] | None, *, timeout_s: float = 30.0) -> ModelTurn:
        payload: dict = {
            "model": self._model,
            "messages": messages,
            "max_tokens": self._max_tokens,
            "store": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        read_timeout = max(5.0, min(float(timeout_s), 45.0))
        try:
            response = requests.post(
                self._url, headers={"Authorization": f"Bearer {self._key}"},
                allow_redirects=False, timeout=(3, read_timeout), json=payload,
            )
            if response.status_code != 200:
                raise ModelUnavailable(f"model provider returned HTTP {response.status_code}")
            return parse_turn(response.json())
        except (requests.RequestException, ValueError):
            raise ModelUnavailable("model provider unavailable") from None
