"""Official DingTalk AI streaming card for single-card read queries.

While a read query is executing, streams the active step (`● 正在查询…`).
Once complete, overwrites the exact same AI card in place with a compact one-line
elapsed-time summary + the final query result — zero leftover progress cards.
"""
import logging
import time
from uuid import UUID

from eureka.integrations.dingtalk.presentation import AI_SIGNATURE_MARKDOWN
from eureka.agent.activity import report_step_label
DEFAULT_AI_CARD_TEMPLATE_ID = "382e4302-551d-4880-bf29-a30acfab2e71.schema"
DEFAULT_AI_CARD_CONTENT_KEY = "msgContent"
CANCELLED_CARD_TEXT = f"办公请求已撤回。\n\n{AI_SIGNATURE_MARKDOWN}"
PAUSED_CARD_TEXT = f"办公请求已暂停，可发送 /resume-request 继续。\n\n{AI_SIGNATURE_MARKDOWN}"
logger = logging.getLogger(__name__)


def close_cancelled_progress_card(sender, task_id, content_key):
    _close_progress_card(sender, f"ai-{task_id}", content_key, CANCELLED_CARD_TEXT, failed=True)


def close_interrupted_progress_card(sender, task_id, content_key):
    # A recovered job can still produce a result. Never imply a business outcome here.
    content = f"进度更新已中断。请以本次请求的后续回复为准。\n\n{AI_SIGNATURE_MARKDOWN}"
    _close_progress_card(sender, f"ai-{task_id}", content_key, content, failed=False)


def _close_progress_card(sender, out_track_id, content_key, content, *, failed):
    finish = getattr(sender, "finish_ai_card", None)
    if not callable(finish):
        return
    try:
        status = finish(out_track_id=out_track_id, content_key=content_key, content=content, failed=failed)
        if status != "ACCEPTED":
            logger.warning("Progress card close not confirmed")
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
    return f"- ● {cleaned}…\n\n{AI_SIGNATURE_MARKDOWN}"


_MARKDOWN_ESCAPES = str.maketrans({char: "\\" + char for char in r"\`*_[]<>!~&#|"})


def escape_card_markdown(text: str) -> str:
    """Render provider-supplied text without honoring explicit markup."""
    return text.translate(_MARKDOWN_ESCAPES)


def result_count(total: int, unit: str, *, partial: bool = False) -> str:
    """A partial page cannot establish the total number of matches."""
    return f"已查到 {total} {unit}，部分结果" if partial else f"共 {total} {unit}"


def numbered(position: int, text: str) -> str:
    return f"〔{position}〕{text}"


def query_summary(subject, status, authorized, *, success=None):
    if not authorized:
        return f"{subject}查询未完成"
    if status in {"partial", "group_partial"}:
        return f"{subject}查询结果不完整"
    if status == "group_not_found":
        return "未找到目标群"
    if status == "no_match":
        return "未找到匹配同事" if subject == "通讯录" else f"未找到匹配{subject}"
    if status in {"clarify", "clarify_group"}:
        return "请确认目标同事" if subject == "通讯录" else f"请确认目标{subject}"
    return success or f"已查询{subject}"


def interruption_notice(reason, *, saved_results="", verified_writes=0):
    """Keep diagnostic codes in the checkpoint, never in the user's recovery message."""
    detail = {
        "incomplete_goal": "还有部分要求未能核实。",
        "goal_conflict": "下一步操作与原请求不符，已暂停。",
        "repeated_write": "为避免重复操作，已暂停提交。",
        "continuation_limit": "本次请求较长，建议分成几步处理。",
        "request_too_large": "本次请求与会话上下文超出处理范围，请缩短请求或分步处理。",
        "timeout": "处理超时，请稍后再试。",
        "response_deadline_exceeded": "处理超时，请稍后再试。",
        "transport_error": "服务连接失败，请稍后再试。",
        "rate_limited": "服务繁忙，请稍后再试。",
        "access_denied": "当前服务无法访问，请联系管理员。",
        "invalid_proposal": "暂时无法确认下一步需要的信息。",
        "invalid_reply": "本次未能生成有效回复，请换一种说法或重新尝试。",
    }.get(reason, "服务暂时不可用，请稍后再试。")
    parts = []
    if verified_writes:
        parts.append(f"此前已确认完成 {verified_writes} 项写入。")
    if saved_results:
        parts.append("已查到的结果如下。\n" + saved_results)
    parts.append(detail + "本轮未执行写入。")
    parts.append("已保存进度。回复“继续”重试，或回复“取消”结束任务。")
    return "\n\n".join(parts)


def render_result_markdown(*, summary_label: str, elapsed_s: float, body: str, failed: bool = False) -> str:
    icon = "✕" if failed else "✓"
    header = f"{icon} {summary_label.strip()} · {format_duration(elapsed_s)}"
    parts = [body.strip(), header] if body and body.strip() else [header]
    parts.append(AI_SIGNATURE_MARKDOWN)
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
        self.trace_target = None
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
    def attempted(self) -> bool:
        return self._attempted

    @property
    def started(self) -> bool:
        return self._started

    def start_step(self, label: str) -> None:
        report_step_label(label)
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
                else:
                    # An ambiguous create may already have delivered the placeholder.
                    self._attempted = status != "FAILED"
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
        if not self._started:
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
        if self.trace_target:
            from eureka.ops import detail
            detail.record(self.trace_target, "reply", "ai_card", content, outcome=status)
        self.final_delivery_unknown = status == "UNKNOWN"
        return status in {"ACCEPTED", "UNKNOWN"}
