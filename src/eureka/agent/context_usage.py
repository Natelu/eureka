"""Task-scoped, numeric-only model-context telemetry (not billing totals)."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from eureka.agent.budget import MAX_MODEL_REQUEST_BYTES, model_usage_count

_CAPTURE = ContextVar("model_context_capture", default=None)
_REPLY = ContextVar("model_context_reply", default=None)


@dataclass
class ContextUsage:
    peak_request_bytes: int | None = None
    peak_input_tokens: int | None = None
    peak_window_tokens: int | None = None
    window_limit_tokens: int | None = None

    def snapshot(self):
        return {k: v for k, v in vars(self).items() if v is not None} or None


@contextmanager
def capture_context_usage():
    usage = ContextUsage()
    token = _CAPTURE.set(usage)
    try:
        yield usage
    finally:
        _CAPTURE.reset(token)


def current_context_usage():
    current = _CAPTURE.get()
    return current.snapshot() if current is not None else None


def record_request(size):
    current = _CAPTURE.get()
    if current is not None:
        current.peak_request_bytes = max(current.peak_request_bytes or 0, size)


def record_response(body, window_limit=None):
    current = _CAPTURE.get()
    if current is None:
        return
    prompt = model_usage_count(body, "prompt_tokens")
    completion = model_usage_count(body, "completion_tokens")
    if prompt is not None and prompt <= 2**40:
        current.peak_input_tokens = max(current.peak_input_tokens or 0, prompt)
        if completion is not None and prompt + completion <= 2**40:
            current.peak_window_tokens = max(current.peak_window_tokens or 0, prompt + completion)
    # A zero explicitly represents an unknown limit; preserve this distinction
    # if configuration changes during checkpoint recovery.
    observed_limit = window_limit if type(window_limit) is int and window_limit > 0 else 0
    if current.window_limit_tokens is None:
        current.window_limit_tokens = observed_limit
    elif current.window_limit_tokens != observed_limit:
        current.window_limit_tokens = 0


@contextmanager
def reply_context_usage(usage):
    token = _REPLY.set(usage)
    try:
        yield
    finally:
        _REPLY.reset(token)


def _count(data, key):
    value = data.get(key)
    return value if type(value) is int and 0 <= value <= 2**40 else None


def context_usage_label(usage=None):
    """Use observed peak per model call, never sum token counts across calls.

    A request-byte limit is a harness limit, not a provider token window.
    Missing provider usage or configuration is not a zero or an estimate.
    """
    usage = _REPLY.get() if usage is None else usage
    if not isinstance(usage, dict):
        return ""
    parts = []
    peak = _count(usage, "peak_window_tokens")
    prompt = _count(usage, "peak_input_tokens")
    limit = _count(usage, "window_limit_tokens")
    if peak is not None and limit:
        parts.append(f"窗口峰值 {peak:,}/{limit:,} tokens（{peak / limit:.0%}）")
    elif prompt is not None:
        parts.append(f"输入峰值 {prompt:,} tokens")
    size = _count(usage, "peak_request_bytes")
    if size is not None:
        # Keep over-limit percentages above 100% so the cause is visible.
        parts.append(f"请求预算 {size / MAX_MODEL_REQUEST_BYTES:.0%}")
    return " · ".join(parts)


def _progress_bar(numerator, denominator):
    # The visual width is capped; the number preserves actual overshoot.
    # A partial final segment must not visually claim 100%.
    filled = min(10, numerator * 10 // denominator)
    return f"{'▰' * filled}{'▱' * (10 - filled)} {numerator / denominator:.0%}"


def context_usage_visual_label(usage=None):
    """A compact one-line display of the measured window or local request limit.

    Show a true model-context bar only for a verified token limit and observed
    same-call peak. Otherwise clearly display the local request-budget bar.
    The numeric-only metrics are already bound to the individual Outbox task.
    """
    usage = _REPLY.get() if usage is None else usage
    if not isinstance(usage, dict):
        return ""
    peak = _count(usage, "peak_window_tokens")
    prompt = _count(usage, "peak_input_tokens")
    limit = _count(usage, "window_limit_tokens")
    size = _count(usage, "peak_request_bytes")
    parts = []
    if peak is not None and limit:
        parts.append(f"Context {_progress_bar(peak, limit)}（{peak:,}/{limit:,} tokens）")
        if size is not None:
            parts.append(f"请求预算 {size / MAX_MODEL_REQUEST_BYTES:.0%}")
    else:
        if size is not None:
            parts.append(f"请求预算 {_progress_bar(size, MAX_MODEL_REQUEST_BYTES)}")
        if prompt is not None:
            parts.append(f"输入 {prompt:,} tokens")
    return " · ".join(parts)
