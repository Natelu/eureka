"""Reusable best-effort StandardCard progress bar for multi-step private tasks."""
from uuid import UUID

AI_SIGNATURE = "由 AI 代发"
PROGRESS_BAR_WIDTH = 10


def render_progress_bar(percent: int, *, width: int = PROGRESS_BAR_WIDTH) -> str:
    """Render a compact unicode progress bar clamped to [0, 100]."""
    clamped = max(0, min(100, int(percent)))
    filled = round((clamped / 100) * width)
    return "█" * filled + "░" * (width - filled)


def build_progress_card(
    *,
    percent: int,
    completed_steps: tuple[str, ...] = (),
    current_step: str | None = None,
    summary: str | None = None,
    failed: bool = False,
) -> dict:
    """Build a button-free DingTalk StandardCard JSON payload showing live percentage progress."""
    clamped = max(0, min(100, int(percent)))
    if failed:
        header_title = f"⚠️ 处理中止 · {clamped}%"
    elif clamped >= 100:
        header_title = "✅ 处理完成 · 100%"
    else:
        header_title = f"⏳ 正在处理 · {clamped}%"

    bar = render_progress_bar(clamped)
    lines = [f"**进度：{clamped}%**  `{bar}`"]

    step_lines: list[str] = []
    for item in completed_steps:
        if isinstance(item, str) and item.strip():
            step_lines.append(f"- ✅ {item.strip()}")
    if current_step and current_step.strip():
        prefix = "⚠️" if failed else "⏳"
        step_lines.append(f"- {prefix} {current_step.strip()}")
    if step_lines:
        lines.append("\n".join(step_lines))

    if summary and summary.strip():
        lines.append(summary.strip())
    lines.append(AI_SIGNATURE)

    return {
        "config": {
            "autoLayout": True,
            "enableForward": False,
        },
        "header": {
            "title": {
                "type": "text",
                "text": header_title,
            },
        },
        "contents": [
            {
                "type": "markdown",
                "text": "\n\n".join(lines),
                "id": "markdown_progress",
            },
        ],
    }


class TaskProgressReporter:
    """Best-effort in-place StandardCard progress updater for one private task.

    Strictly non-sensitive (generic stage labels and percentages only) and never raises
    on card API failures so business execution and Outbox delivery remain unaffected.
    """

    def __init__(self, sender, employee: str, task_id: UUID):
        self._sender = sender
        self._employee = employee
        self.card_biz_id = f"prog-{task_id}"
        self._sent = False
        self._closed = False
        self._percent = 0
        self._completed: list[str] = []
        self._current: str | None = None

    @property
    def enabled(self) -> bool:
        return (
            self._sender is not None
            and bool(self._employee)
            and callable(getattr(self._sender, "send_progress_card", None))
            and callable(getattr(self._sender, "update_progress_card", None))
        )

    @property
    def sent(self) -> bool:
        return self._sent

    def _emit(self, *, summary: str | None = None, failed: bool = False) -> None:
        if not self.enabled:
            return
        card_data = build_progress_card(
            percent=self._percent,
            completed_steps=tuple(self._completed),
            current_step=self._current,
            summary=summary,
            failed=failed,
        )
        try:
            if not self._sent:
                status, _ = self._sender.send_progress_card(
                    self._employee, card_biz_id=self.card_biz_id, card_data=card_data,
                )
                if status == "ACCEPTED":
                    self._sent = True
            else:
                self._sender.update_progress_card(
                    card_biz_id=self.card_biz_id, card_data=card_data,
                )
        except Exception:
            # Progress updates are purely UX feedback and must never abort the task.
            pass

    def _record_completed(self, label: str | None) -> None:
        if not isinstance(label, str):
            return
        cleaned = label.strip().rstrip("….")
        if cleaned and (not self._completed or self._completed[-1] != cleaned):
            self._completed.append(cleaned)

    def advance(self, percent: int, step_label: str, *, completed_label: str | None = None) -> None:
        if self._closed or not self.enabled:
            return
        if completed_label is not None:
            self._record_completed(completed_label)
        elif self._current is not None:
            self._record_completed(self._current)
        self._percent = max(self._percent, min(99, int(percent)))
        self._current = step_label.strip() if isinstance(step_label, str) and step_label.strip() else None
        self._emit()

    def complete(self, summary: str, *, completed_label: str | None = None) -> None:
        if self._closed or not self._sent:
            self._closed = True
            return
        if completed_label is not None:
            self._record_completed(completed_label)
        elif self._current is not None:
            self._record_completed(self._current)
        self._current = None
        self._percent = 100
        self._closed = True
        self._emit(summary=summary, failed=False)

    def fail(self, summary: str) -> None:
        if self._closed or not self._sent:
            self._closed = True
            return
        self._closed = True
        self._emit(summary=summary, failed=True)
