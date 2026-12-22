"""Resume a private todo query from its original provider's checkpoint."""
from dataclasses import asdict, dataclass, field
from datetime import date
import logging
from time import monotonic
from uuid import UUID

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.todo_filters import filter_todos
from eureka.tasks.todo_read_reply import MAX_TODO_DISPLAY
from eureka.tools.gateway import TODO_LIST_TOOL, read_todo_list
from eureka.tools.gateway_todo import filter_todos_by_due_date

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TodoReadOutcome:
    result: TodoListResult = field(repr=False)
    credential_ref: UUID = field(repr=False)
    is_done: bool | None = False
    filter_label: str = ""
    due_range: tuple[date | None, date | None] | None = None
    display_limit: int = MAX_TODO_DISPLAY
    titles_only: bool = False


def execute_todo_read(conn, lease, execution, proposal, *, oauth, pilot_actor, todo_mcp, dws_mcp, enabled,
                      stream, question_cipher, step_no=1, step_limit=MAX_AGENT_STEPS):
    is_done, ref = proposal.todo_is_done, execution.credential_ref
    due_after, due_before = proposal.todo_due_after, proposal.todo_due_before
    due_range = (due_after, due_before) if (due_after is not None or due_before is not None) else None
    if not enabled:
        return TodoReadOutcome(TodoListResult("denied"), ref, is_done, due_range=due_range), None

    channel = "dws" if dws_mcp is not None else "todo_mcp" if todo_mcp is not None else "openapi"
    coverage = {"dws": "personal_org_delegated", "todo_mcp": "personal_org", "openapi": "org_only"}[channel]
    stream.start_step("查询本组织及个人待办")

    def failed(status):
        return TodoListResult(status, coverage=coverage)

    def observe():
        started = monotonic()
        extra = {}
        if due_range is not None:
            extra = {"due_after": due_after, "due_before": due_before}
        result = read_todo_list(conn, oauth, lease, is_done=is_done, pilot_actor=pilot_actor,
                                todo_mcp=todo_mcp, dws_mcp=dws_mcp, expected_ref=ref, **extra)
        if due_range is not None:
            result = filter_todos_by_due_date(result, due_after=due_after, due_before=due_before)
        logger.info("todo_tool_finished", extra=log_fields(
            "agent_tool_result", tool_id=TODO_LIST_TOOL, step_id=step_no, tool_call_id=f"{lease.task_id}:{step_no}",
            outcome=result.status, elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return result

    due_after_iso = due_after.isoformat() if due_after is not None else None
    due_before_iso = due_before.isoformat() if due_before is not None else None

    def encode(result):
        return {
            "tool": TODO_LIST_TOOL, "channel": channel, "is_done": is_done,
            "due_after": due_after_iso, "due_before": due_before_iso,
            "status": result.status,
            "coverage": result.coverage, "items": [asdict(item) for item in result.items],
            "mcp_credential_ref": str(result.mcp_credential_ref) if result.mcp_credential_ref else None,
        }

    def decode(saved):
        if (saved.get("tool"), saved.get("channel"), saved.get("is_done"),
                saved.get("due_after"), saved.get("due_before")) != (
            TODO_LIST_TOOL, channel, is_done, due_after_iso, due_before_iso,
        ):
            return failed("unavailable")
        mcp_ref = saved["mcp_credential_ref"]
        return TodoListResult(saved["status"], tuple(TodoItem(**item) for item in saved["items"]),
                              saved["coverage"], UUID(mcp_ref) if mcp_ref is not None else None)

    if execution.checkpoint is None:
        result = observe()
    else:
        result = checkpoint_observation(conn, lease, execution.principal, question_cipher, ref, step_no,
                                        observe, encode=encode, decode=decode, failed=failed, step_limit=step_limit)
    result, label = filter_todos(result, proposal, execution.received_at)
    limit = proposal.todo_display_limit
    return TodoReadOutcome(
        result, ref, is_done, label, due_range=due_range,
        display_limit=MAX_TODO_DISPLAY if limit is None else limit, titles_only=proposal.todo_titles_only,
    ), stream
