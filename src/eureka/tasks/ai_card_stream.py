"""Official DingTalk AI streaming card for single-card read queries.

While a read query is executing, streams the active step (`● 正在查询…`).
Once complete, overwrites the exact same AI card in place with a compact one-line
elapsed-time summary + the final query result — zero leftover progress cards.
"""
import logging
import time
from uuid import UUID

AI_SIGNATURE = "由 AI 代发"
DEFAULT_AI_CARD_TEMPLATE_ID = "382e4302-551d-4880-bf29-a30acfab2e71.schema"
DEFAULT_AI_CARD_CONTENT_KEY = "msgContent"
CANCELLED_CARD_TEXT = f"办公请求已撤回。\n\n{AI_SIGNATURE}"
PAUSED_CARD_TEXT = f"办公请求已暂停，可发送 /resume-request 继续。\n\n{AI_SIGNATURE}"
logger = logging.getLogger(__name__)


def close_cancelled_progress_card(sender, task_id, content_key):
    _close_progress_card(sender, f"ai-{task_id}", content_key, CANCELLED_CARD_TEXT, failed=True)


def _close_progress_card(sender, out_track_id, content_key, content, *, failed):
    finish = getattr(sender, "finish_ai_card", None)
    if not callable(finish):
        return
    try:
        finish(out_track_id=out_track_id, content_key=content_key, content=content, failed=failed)
    except Exception as exc:
        logger.warning("Stopped AI card update failed (%s)", type(exc).__name__)


def format_duration(seconds: float) -> str:
    if seconds < 0.05:
        return "<0.1s"
    if seconds < 10:
        return f"{seconds:.1f}s"
    return f"{int(round(seconds))}s"


def render_loading_markdown(step_label: str) -> str:
    cleaned = step_label.strip().rstrip("….")
    return f"- ● {cleaned}…\n\n{AI_SIGNATURE}"


_MARKDOWN_ESCAPES = str.maketrans({char: "\\" + char for char in r"\`*_[]<>!~&#|"})


def escape_card_markdown(text: str) -> str:
    """Render provider-supplied text without honoring explicit markup."""
    return text.translate(_MARKDOWN_ESCAPES)


def render_result_markdown(*, summary_label: str, elapsed_s: float, body: str, failed: bool = False) -> str:
    icon = "✕" if failed else "✓"
    header = f"{icon} {summary_label.strip()} · {format_duration(elapsed_s)}"
    parts = [body.strip(), header] if body and body.strip() else [header]
    parts.append(AI_SIGNATURE)
    return "\n\n".join(parts)


class AICardStreamReporter:
    """Single-card lifecycle controller for DingTalk official AI streaming cards.

    - `start_step()` creates & delivers the AI card in INPUTING state on the first call,
      or streams updated loading text if called again.
    - `finish_with_result()` overwrites the exact same card in place with a compact
      one-line elapsed summary + final body and transitions flowStatus to FINISHED/FAILED.
      Returns True iff DingTalk accepted the finalized card (otherwise caller falls back
      to normal Outbox text delivery).
    """

    def __init__(
        self,
        sender,
        employee: str,
        task_id: UUID,
        *,
        template_id: str = DEFAULT_AI_CARD_TEMPLATE_ID,
        content_key: str = DEFAULT_AI_CARD_CONTENT_KEY,
        started_at: float | None = None,
        clock=time.monotonic,
        before_step=None,
    ):
        self._sender = sender
        self._employee = employee
        self.out_track_id = f"ai-{task_id}"
        self._template_id = template_id
        self._content_key = content_key
        self._clock = clock
        self._origin = self._clock() if started_at is None else started_at
        self._started = False
        self._attempted = False
        self._disabled = False
        self._closed = False
        self.final_delivery_unknown = False
        self._before_step = before_step

    def cancel(self):
        self._stop(CANCELLED_CARD_TEXT, failed=True)

    def pause(self):
        self._stop(PAUSED_CARD_TEXT, failed=False)

    def _stop(self, content, *, failed):
        if self._attempted and not self._closed:
            self._closed = True
            _close_progress_card(self._sender, self.out_track_id, self._content_key, content, failed=failed)

    @property
    def enabled(self) -> bool:
        return (
            not self._disabled
            and self._sender is not None
            and bool(self._employee)
            and callable(getattr(self._sender, "start_ai_card", None))
            and callable(getattr(self._sender, "stream_ai_card", None))
            and callable(getattr(self._sender, "finish_ai_card", None))
        )

    def silence_unstarted(self) -> None:
        # Reuse the existing interaction; never abandon a card already shown.
        if not self._attempted:
            self._disabled = True

    @property
    def started(self) -> bool:
        return self._started

    def start_step(self, label: str) -> None:
        if self._closed or not self.enabled:
            return
        if not isinstance(label, str) or not label.strip():
            return
        if self._before_step is not None:
            self._before_step(first=not self._started)
        elapsed = format_duration(max(0.0, self._clock() - self._origin))
        content = render_loading_markdown(f"{label} · 已用 {elapsed}")
        try:
            if not self._started:
                self._attempted = True
                status = self._sender.start_ai_card(
                    self._employee,
                    out_track_id=self.out_track_id,
                    template_id=self._template_id,
                    content_key=self._content_key,
                    initial_content=content,
                )
                if status == "ACCEPTED":
                    self._started = True
                elif status == "FAILED":
                    self._disabled = True
            else:
                status = self._sender.stream_ai_card(
                    out_track_id=self.out_track_id,
                    content_key=self._content_key,
                    content=content,
                    is_finalize=False,
                    is_error=False,
                )
                if status == "FAILED":
                    self._disabled = True
        except Exception:
            self._disabled = True

    def finish_with_result(self, summary_label: str, body: str, *, failed: bool = False) -> bool:
        """Overwrite the AI card in place with 1-line elapsed summary + final body."""
        if self._closed:
            return False
        self._closed = True
        if not self._started or self._disabled:
            return False
        elapsed_s = max(0.0, self._clock() - self._origin)
        content = render_result_markdown(
            summary_label=summary_label,
            elapsed_s=elapsed_s,
            body=body,
            failed=failed,
        )
        try:
            status = self._sender.finish_ai_card(
                out_track_id=self.out_track_id,
                content_key=self._content_key,
                content=content,
                # The body already explains a business failure. Finish the transport normally
                # so DingTalk can still render that explanation.
                failed=False,
            )
        except Exception as exc:
            # The transport may have accepted the final payload before raising.
            logger.warning("Final AI card delivery unknown (%s)", type(exc).__name__)
            status = "UNKNOWN"
        self.final_delivery_unknown = status == "UNKNOWN"
        return status in {"ACCEPTED", "UNKNOWN"}
