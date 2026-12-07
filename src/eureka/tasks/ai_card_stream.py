"""Official DingTalk AI streaming card live activity timeline (Codex/Antigravity style).

Uses DingTalk AI Card (`createAndDeliver` + `/v1.0/card/streaming` + `flowStatus` lifecycle)
to show real tool-execution steps, targets, outcomes, and actual elapsed times — never
hardcoded fake percentages.
"""
from dataclasses import dataclass
import time
from uuid import UUID

AI_SIGNATURE = "由 AI 代发"
DEFAULT_AI_CARD_TEMPLATE_ID = "382e4302-551d-4880-bf29-a30acfab2e71.schema"
DEFAULT_AI_CARD_CONTENT_KEY = "msgContent"

FLOW_PROCESSING = "1"
FLOW_INPUTING = "2"
FLOW_FINISHED = "3"
FLOW_FAILED = "5"


def _format_duration(seconds: float) -> str:
    if seconds < 0.05:
        return "<0.1s"
    if seconds < 10:
        return f"{seconds:.1f}s"
    return f"{int(round(seconds))}s"


@dataclass
class _StepEntry:
    label: str
    started_at: float
    status: str = "running"  # "running" | "done" | "failed"
    outcome: str | None = None
    elapsed_s: float | None = None


def render_activity_markdown(
    steps: list[_StepEntry],
    *,
    footer: str | None = None,
) -> str:
    """Render a clean real-time tool execution timeline in Markdown."""
    lines: list[str] = []
    for entry in steps:
        if entry.status == "done":
            suffix_parts = []
            if entry.outcome:
                suffix_parts.append(entry.outcome)
            if entry.elapsed_s is not None:
                suffix_parts.append(_format_duration(entry.elapsed_s))
            detail = f" — {' · '.join(suffix_parts)}" if suffix_parts else ""
            lines.append(f"- ✓ {entry.label}{detail}")
        elif entry.status == "failed":
            suffix_parts = []
            if entry.outcome:
                suffix_parts.append(entry.outcome)
            if entry.elapsed_s is not None:
                suffix_parts.append(_format_duration(entry.elapsed_s))
            detail = f" — {' · '.join(suffix_parts)}" if suffix_parts else ""
            lines.append(f"- ✕ {entry.label}{detail}")
        else:
            lines.append(f"- ● {entry.label}…")

    sections: list[str] = []
    if lines:
        sections.append("\n".join(lines))
    if footer and footer.strip():
        sections.append(footer.strip())
    sections.append(AI_SIGNATURE)
    return "\n\n".join(sections)


class AICardStreamReporter:
    """Best-effort live DingTalk AI Streaming Card reporter for one private task.

    - Starts an official DingTalk AI card in PROCESSING state on the first real step.
    - Streams full Markdown updates via `PUT /v1.0/card/streaming` as each tool starts/finishes.
    - Finalizes (`isFinalize=True` + `flowStatus=FINISHED|FAILED`) on completion.
    - Never raises or blocks business execution on card API errors (including missing permissions).
    """

    def __init__(
        self,
        sender,
        employee: str,
        task_id: UUID,
        *,
        template_id: str = DEFAULT_AI_CARD_TEMPLATE_ID,
        content_key: str = DEFAULT_AI_CARD_CONTENT_KEY,
        clock=time.monotonic,
    ):
        self._sender = sender
        self._employee = employee
        self.out_track_id = f"ai-{task_id}"
        self._template_id = template_id
        self._content_key = content_key
        self._clock = clock
        self._steps: list[_StepEntry] = []
        self._started = False
        self._disabled = False
        self._closed = False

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

    @property
    def started(self) -> bool:
        return self._started

    def _finish_running_step(self, *, status: str = "done", outcome: str | None = None,
                             now: float | None = None) -> None:
        if not self._steps or self._steps[-1].status != "running":
            return
        cur = self._steps[-1]
        cur.status = status
        cur.elapsed_s = max(0.0, (self._clock() if now is None else now) - cur.started_at)
        if outcome is not None and outcome.strip():
            cur.outcome = outcome.strip()

    def _push_live(self) -> None:
        if not self.enabled:
            return
        content = render_activity_markdown(self._steps)
        try:
            if not self._started:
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
                    # E.g. missing Card.Streaming.Write: stop streaming further updates silently.
                    self._disabled = True
        except Exception:
            self._disabled = True

    def start_step(self, label: str, *, previous_outcome: str | None = None) -> None:
        """Finish any currently running step and start a new real execution step."""
        if self._closed or not self.enabled:
            return
        cleaned = label.strip().rstrip("….") if isinstance(label, str) else ""
        if not cleaned:
            return
        now = self._clock()
        self._finish_running_step(status="done", outcome=previous_outcome, now=now)
        self._steps.append(_StepEntry(label=cleaned, started_at=now))
        self._push_live()

    def finish_step(self, outcome: str | None = None) -> None:
        """Mark the current running step as completed with its real outcome."""
        if self._closed or not self._started or self._disabled:
            return
        self._finish_running_step(status="done", outcome=outcome)
        self._push_live()

    def complete(self, footer: str, *, last_outcome: str | None = None) -> None:
        """Finalize the AI card in FINISHED state."""
        if self._closed:
            return
        self._closed = True
        if not self._started or self._disabled:
            return
        self._finish_running_step(status="done", outcome=last_outcome)
        content = render_activity_markdown(self._steps, footer=footer)
        try:
            self._sender.finish_ai_card(
                out_track_id=self.out_track_id,
                content_key=self._content_key,
                content=content,
                failed=False,
            )
        except Exception:
            pass

    def fail(self, footer: str, *, last_outcome: str | None = None) -> None:
        """Finalize the AI card in FAILED state."""
        if self._closed:
            return
        self._closed = True
        if not self._started or self._disabled:
            return
        self._finish_running_step(status="failed", outcome=last_outcome)
        content = render_activity_markdown(self._steps, footer=footer)
        try:
            self._sender.finish_ai_card(
                out_track_id=self.out_track_id,
                content_key=self._content_key,
                content=content,
                failed=True,
            )
        except Exception:
            pass
