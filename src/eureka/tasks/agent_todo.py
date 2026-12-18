"""Resume a private todo query from its original provider's checkpoint."""
from dataclasses import asdict, dataclass, field
import logging
from time import monotonic
from uuid import UUID

from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tools.gateway import TODO_LIST_TOOL, read_todo_list

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TodoReadOutcome:
    result: TodoListResult = field(repr=False)
    credential_ref: UUID = field(repr=False)
    is_done: bool | None = False
    filter_label: str = ""
    due: str = "any"
    priority: str = "any"


def execute_todo_read(conn, lease, execution, proposal, *, oauth, pilot_actor, todo_mcp, dws_mcp, enabled,
                      stream, question_cipher):
    is_done, ref = proposal.todo_is_done, execution.credential_ref
    if not enabled:
        return TodoReadOutcome(TodoListResult("denied"), ref, is_done), None

    channel = "dws" if dws_mcp is not None else "todo_mcp" if todo_mcp is not None else "openapi"
    coverage = {"dws": "personal_org_delegated", "todo_mcp": "personal_org", "openapi": "org_only"}[channel]
    stream.start_step("查询本组织及个人待办")

    def failed(status):
        return TodoListResult(status, coverage=coverage)

    def observe():
        started = monotonic()
        result = read_todo_list(conn, oauth, lease, is_done=is_done, pilot_actor=pilot_actor,
                                todo_mcp=todo_mcp, dws_mcp=dws_mcp, expected_ref=ref)
        logger.info("todo_tool_finished", extra=log_fields(
            "agent_tool_result", tool_id=TODO_LIST_TOOL, step_id=1, tool_call_id=f"{lease.task_id}:1",
            outcome=result.status, elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return result

    def encode(result):
        return {
            "tool": TODO_LIST_TOOL, "channel": channel, "is_done": is_done, "status": result.status,
            "coverage": result.coverage, "items": [asdict(item) for item in result.items],
            "mcp_credential_ref": str(result.mcp_credential_ref) if result.mcp_credential_ref else None,
        }

    def decode(saved):
        if (saved.get("tool"), saved.get("channel"), saved.get("is_done")) != (TODO_LIST_TOOL, channel, is_done):
            return failed("unavailable")
        mcp_ref = saved["mcp_credential_ref"]
        return TodoListResult(saved["status"], tuple(TodoItem(**item) for item in saved["items"]),
                              saved["coverage"], UUID(mcp_ref) if mcp_ref is not None else None)

    if execution.checkpoint is None:
        result = observe()
    else:
        result = checkpoint_observation(conn, lease, execution.principal, question_cipher, ref, 1,
                                        observe, encode=encode, decode=decode, failed=failed)
    label = ""
    if proposal.todo_due:
        result, label = filter_todos(result, proposal, execution.received_at)
    return TodoReadOutcome(result, ref, is_done, label, proposal.todo_due or "any", proposal.todo_priority or "any"), stream


def filter_todos(result, proposal, received_at):
    """Apply filters to all retrieved rows before the reply's display limit."""
    from dataclasses import replace
    from datetime import datetime, timedelta
    from eureka.agent.planner import CALENDAR_ZONE

    due = proposal.todo_due
    today = received_at.astimezone(CALENDAR_ZONE).date()
    label = {"any": "", "yesterday": "昨天到期", "today": "今天到期", "tomorrow": "明天到期",
             "after_tomorrow": "后天到期", "last_week": "上周到期", "week": "本周到期", "next_week": "下周到期",
             "overdue": "已逾期", "unknown": "未取得截止时间"}[due]
    high = proposal.todo_priority == "high"
    if high:
        label += "高优先级"

    def matches(item):
        if high and item.priority not in (30, 40):
            return False
        if due == "any":
            return True
        if due == "unknown":
            return item.due_time is None
        if item.due_time is None:
            return False
        if due == "overdue":
            return not item.done and item.due_time < int(received_at.timestamp() * 1000)
        day = datetime.fromtimestamp(item.due_time / 1000, CALENDAR_ZONE).date()
        if due in {"last_week", "week", "next_week"}:
            week = today + timedelta(weeks={"last_week": -1, "week": 0, "next_week": 1}[due])
            return day.isocalendar()[:2] == week.isocalendar()[:2]
        return day == today + timedelta(days={"yesterday": -1, "today": 0, "tomorrow": 1, "after_tomorrow": 2}[due])

    if result.status in {"ok", "partial"}:
        items = tuple(item for item in result.items if matches(item))
        status = "partial" if result.status == "partial" else "ok" if items else "no_match"
        result = replace(result, status=status, items=items)
    return result, label
