"""DWS Todo MCP write, detail readback, and safety guards reusing E-004 delegated grants."""
from collections.abc import Callable
from dataclasses import dataclass, field
import json
from uuid import UUID

from eureka.ops.collector import verified_write
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, SERVER_TODO, _error_code, _unwrap_objects,
)
from eureka.integrations.dingtalk.todo import (
    ALLOWED_PRIORITIES, COMMAND, MAX_DUE_TIME_MS, MAX_READBACK_ATTEMPTS, MIN_DUE_TIME_MS,
    _identifier, _validate_due_time, _validate_priority, validate_todo_subject,
)
from eureka.tasks.leases import _require_owner, finish_with_reply
from eureka.tasks.write_operations import (
    WritePlan, WriteReadback, _grant_current, record_write_readback, record_write_receipt,
    reserve_write, write_receipt_for_readback,
)

DWS_TODO_PROVIDER = "dingtalk-dws-mcp"
TODO_COMPLETE_TOOL = "todo.complete"
TODO_REOPEN_TOOL = "todo.reopen"
TODO_UPDATE_TOOL = "todo.update"
TODO_DELETE_TOOL = "todo.delete"
TODO_MUTATION_TOOLS = (TODO_COMPLETE_TOOL, TODO_REOPEN_TOOL, TODO_UPDATE_TOOL, TODO_DELETE_TOOL)

MCP_TOOL_GET_DETAIL = "get_todo_detail"
MCP_TOOL_UPDATE_DONE = "update_todo_done_status"
MCP_TOOL_UPDATE_TASK = "update_todo_task"
MCP_TOOL_DELETE_TASK = "delete_todo"

_EXTERNAL_SOURCES = frozenset({"HRM", "OA", "APPROVAL", "ATTENDANCE", "WORKFLOW"})
_PERSONAL_BIZ_TAGS = frozenset({"", "teambition", "dingtalk", "personal"})
_NOT_FOUND_HINTS = ("bad taskid", "not found", "not exist", "不存在", "已删除", "deleted")


@dataclass(frozen=True)
class DwsTodoDetail:
    task_id: str = field(repr=False)
    subject: str = field(repr=False)
    done: bool
    due_time: int | None = None
    priority: int | None = None
    description: str | None = field(default=None, repr=False)
    biz_tag: str | None = None
    source: str | None = None
    tenant_type: str | None = None
    executor_count: int = 1
    participant_count: int = 0
    modified_time: int | None = None


@dataclass(frozen=True)
class TodoDetailResult:
    status: str  # "ok" | "not_found" | "denied" | "unavailable"
    detail: DwsTodoDetail | None = field(default=None, repr=False)


def _is_not_found_payload(payload: dict) -> bool:
    code = (_error_code(payload) or "").lower()
    msg = str(payload.get("errorMsg") or payload.get("message") or "").lower()
    combined = f"{code} {msg}"
    return any(hint in combined for hint in _NOT_FOUND_HINTS)


def _parse_todo_detail_model(model, expected_task_id: str) -> DwsTodoDetail | None:
    if not isinstance(model, dict):
        return None
    raw_id = model.get("taskId")
    task_id = str(raw_id) if raw_id is not None else ""
    subject = model.get("subject")
    done = model.get("isDone")
    if (not _identifier(task_id) or task_id != expected_task_id
            or not isinstance(subject, str) or not subject.strip()
            or type(done) is not bool):
        return None
    raw_due = model.get("dueTime")
    due_time = raw_due if type(raw_due) is int and MIN_DUE_TIME_MS <= raw_due <= MAX_DUE_TIME_MS else None
    raw_prio = model.get("priority")
    priority = raw_prio if type(raw_prio) is int and raw_prio in ALLOWED_PRIORITIES else None
    raw_desc = model.get("description")
    description = raw_desc.strip() if isinstance(raw_desc, str) and raw_desc.strip() else None
    biz_tag = model.get("bizTag") if isinstance(model.get("bizTag"), str) else None
    source = model.get("source") if isinstance(model.get("source"), str) else None
    tenant_type = model.get("tenantType") if isinstance(model.get("tenantType"), str) else None
    executors = model.get("executorIds")
    exec_count = len(executors) if isinstance(executors, list) and executors else 1
    participants = model.get("participantIds")
    part_count = len(participants) if isinstance(participants, list) else 0
    mod_time = model.get("modifiedTime") if type(model.get("modifiedTime")) is int else None
    return DwsTodoDetail(
        task_id=task_id,
        subject=subject.strip(),
        done=done,
        due_time=due_time,
        priority=priority,
        description=description,
        biz_tag=biz_tag,
        source=source,
        tenant_type=tenant_type,
        executor_count=exec_count,
        participant_count=part_count,
        modified_time=mod_time,
    )


def _is_external_system_todo(detail: DwsTodoDetail) -> bool:
    source_upper = (detail.source or "").strip().upper()
    if source_upper in _EXTERNAL_SOURCES:
        return True
    biz_lower = (detail.biz_tag or "").strip().lower()
    if detail.tenant_type == "org" and biz_lower not in _PERSONAL_BIZ_TAGS:
        return True
    return False


def check_todo_mutable(detail: DwsTodoDetail, action: str) -> tuple[bool, str | None]:
    """Enforce conservative mutation safety guards before staging a confirmation card."""
    if action not in ("complete", "reopen", "update", "delete"):
        return False, "不支持的待办操作类型。"
    if _is_external_system_todo(detail):
        return False, "该待办来自外部业务系统集成，不支持通过机器人修改、变更状态或删除。"
    if action == "delete" and detail.executor_count > 1:
        return False, "该待办包含多位执行人，删除会影响所有执行人，暂不支持通过机器人删除。"
    if action == "update" and detail.executor_count > 1:
        return False, "该待办包含多位执行人，为避免影响协作方，暂不支持通过机器人直接修改。"
    if action == "complete" and detail.done:
        return False, "该待办已经是已完成状态，无需重复标记。"
    if action == "reopen" and not detail.done:
        return False, "该待办当前已是未完成状态，无需重新打开。"
    return True, None


def _call_mcp_with_detail_status(client: DwsMcpClient, tool_name: str, arguments: dict,
                                 access_token: str, *, request_id: int) -> tuple[str, list[dict] | None]:
    """Like DwsMcpClient.call_tool, additionally distinguishing explicit not-found payloads."""
    endpoint = client.settings.server_url(SERVER_TODO)
    if endpoint is None or not isinstance(access_token, str) or not access_token.strip():
        return "denied", None
    import requests
    from eureka.integrations.dingtalk.dws_mcp import DENIED_ERROR_CODES, _decode_bounded_response

    try:
        response = requests.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {access_token}",
                "x-user-access-token": access_token,
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
            allow_redirects=False,
            timeout=(3, 15),
            stream=True,
        )
    except requests.RequestException:
        return "unavailable", None
    try:
        if response.status_code in (401, 403):
            return "denied", None
        if response.status_code == 404:
            return "not_found", None
        if response.status_code != 200:
            return "unavailable", None
        envelope = _decode_bounded_response(response)
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()
    if not isinstance(envelope, dict):
        return "unavailable", None
    if envelope.get("error") is not None:
        err = envelope["error"]
        if isinstance(err, dict):
            if _error_code(err) in DENIED_ERROR_CODES:
                return "denied", None
            if _is_not_found_payload(err):
                return "not_found", None
        return "unavailable", None
    result = envelope.get("result")
    if envelope.get("jsonrpc") != "2.0" or envelope.get("id") != request_id or not isinstance(result, dict):
        return "unavailable", None

    def _classify_payload(payload: dict) -> tuple[str, list[dict] | None]:
        if result.get("isError") is True or payload.get("success") is False:
            if _error_code(payload) in DENIED_ERROR_CODES:
                return "denied", None
            if _is_not_found_payload(payload):
                return "not_found", None
            return "unavailable", None
        return "ok", list(_unwrap_objects(payload))

    blocks = result.get("content")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if not isinstance(text, str):
                continue
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            if isinstance(payload, dict):
                return _classify_payload(payload)

    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return _classify_payload(structured)
    return "unavailable", None


@dataclass(frozen=True)
class DwsTodoWriteSource:
    """Per-user delegated DWS Todo MCP adapter for detail readback and mutations."""

    principal: Principal
    settings: DwsMcpSettings
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)

    def _preflight(self, actor: Principal) -> tuple[str, DwsMcpClient | None]:
        if (actor != self.principal
                or not self.settings.allows(actor)
                or self.grant_is_current() is not True):
            return "denied", None
        if not isinstance(self.access_token, str) or not self.access_token.strip():
            return "unavailable", None
        client = DwsMcpClient(self.settings)
        admission = client.check_cli_admission(self.access_token)
        if admission != "allowed":
            return ("denied" if admission == "denied" else "unavailable"), None
        if self.grant_is_current() is not True:
            return "denied", None
        identity = client.verify_self_identity(actor, self.access_token)
        if identity != "verified":
            return ("denied" if identity == "denied" else "unavailable"), None
        if self.grant_is_current() is not True:
            return "denied", None
        return "ok", client

    def get_detail(self, actor: Principal, task_id: str, *, _preflight_client: DwsMcpClient | None = None) -> TodoDetailResult:
        if not _identifier(task_id):
            return TodoDetailResult("unavailable")
        if _preflight_client is not None:
            if actor != self.principal or self.grant_is_current() is not True:
                return TodoDetailResult("denied")
            client = _preflight_client
        else:
            st, client = self._preflight(actor)
            if st != "ok" or client is None:
                return TodoDetailResult(st)
        status, payloads = _call_mcp_with_detail_status(
            client, MCP_TOOL_GET_DETAIL, {"taskId": task_id}, self.access_token, request_id=2,
        )
        if self.grant_is_current() is not True:
            return TodoDetailResult("denied")
        if status != "ok" or not payloads:
            return TodoDetailResult(status if status in ("not_found", "denied", "unavailable") else "unavailable")
        model = next(
            (obj.get("todoDetailModel") for obj in payloads if isinstance(obj.get("todoDetailModel"), dict)),
            None,
        )
        if model is None:
            return TodoDetailResult("not_found")
        if model.get("isDeleted") is True:
            return TodoDetailResult("not_found")
        parsed = _parse_todo_detail_model(model, task_id)
        if parsed is None:
            return TodoDetailResult("unavailable")
        return TodoDetailResult("ok", parsed)

    def update_done_status(self, actor: Principal, task_id: str, *, is_done: bool) -> str:
        if not _identifier(task_id) or type(is_done) is not bool:
            return "denied"
        st, client = self._preflight(actor)
        if st != "ok" or client is None:
            return st
        status, _ = client.call_tool(
            SERVER_TODO, MCP_TOOL_UPDATE_DONE,
            {"taskId": task_id, "isDone": "true" if is_done else "false"},
            self.access_token, request_id=3,
        )
        if self.grant_is_current() is not True:
            return "denied"
        return status

    def update_task(self, actor: Principal, task_id: str, *, subject: str | None = None,
                    due_time: int | None = None, priority: int | None = None) -> str:
        if not _identifier(task_id):
            return "denied"
        req: dict = {"taskId": task_id}
        if subject is not None:
            validate_todo_subject(subject)
            req["subject"] = subject
        if due_time is not None:
            req["dueTime"] = _validate_due_time(due_time)
        if priority is not None:
            req["priority"] = _validate_priority(priority)
        if len(req) <= 1:
            return "denied"
        st, client = self._preflight(actor)
        if st != "ok" or client is None:
            return st
        status, _ = client.call_tool(
            SERVER_TODO, MCP_TOOL_UPDATE_TASK,
            {"TodoUpdateRequest": req},
            self.access_token, request_id=4,
        )
        if self.grant_is_current() is not True:
            return "denied"
        return status

    def delete_task(self, actor: Principal, task_id: str) -> str:
        if not _identifier(task_id):
            return "denied"
        st, client = self._preflight(actor)
        if st != "ok" or client is None:
            return st
        status, _ = client.call_tool(
            SERVER_TODO, MCP_TOOL_DELETE_TASK,
            {"taskId": task_id},
            self.access_token, request_id=5,
        )
        if self.grant_is_current() is not True:
            return "denied"
        return status


def todo_done_plan(task_id: str, *, is_done: bool) -> WritePlan:
    if not _identifier(task_id) or type(is_done) is not bool:
        raise ValueError("invalid todo done plan")
    tool = TODO_COMPLETE_TOOL if is_done else TODO_REOPEN_TOOL
    return WritePlan(tool, DWS_TODO_PROVIDER, task_id, {"taskId": task_id, "isDone": is_done})


def todo_update_plan(task_id: str, *, subject: str, due_time: int | None = None,
                     priority: int | None = None) -> WritePlan:
    if not _identifier(task_id):
        raise ValueError("invalid todo task_id")
    validate_todo_subject(subject)
    args: dict = {"taskId": task_id, "subject": subject}
    if due_time is not None:
        args["dueTime"] = _validate_due_time(due_time)
    if priority is not None:
        args["priority"] = _validate_priority(priority)
    return WritePlan(TODO_UPDATE_TOOL, DWS_TODO_PROVIDER, task_id, args)


def todo_delete_plan(task_id: str) -> WritePlan:
    if not _identifier(task_id):
        raise ValueError("invalid todo task_id")
    return WritePlan(TODO_DELETE_TOOL, DWS_TODO_PROVIDER, task_id, {"taskId": task_id})


def is_dws_todo_mutation_plan(plan: WritePlan) -> bool:
    return plan.provider == DWS_TODO_PROVIDER and plan.tool in TODO_MUTATION_TOOLS


def _matches_mutation_plan(plan: WritePlan) -> bool:
    try:
        args = plan.arguments
        task_id = args.get("taskId")
        if plan.tool == TODO_COMPLETE_TOOL:
            return plan == todo_done_plan(task_id, is_done=True)
        if plan.tool == TODO_REOPEN_TOOL:
            return plan == todo_done_plan(task_id, is_done=False)
        if plan.tool == TODO_UPDATE_TOOL:
            return plan == todo_update_plan(
                task_id, subject=args.get("subject"),
                due_time=args.get("dueTime"), priority=args.get("priority"),
            )
        if plan.tool == TODO_DELETE_TOOL:
            return plan == todo_delete_plan(task_id)
    except (AttributeError, ValueError, TypeError):
        return False
    return False


def _matches_private_dws_task(conn, lease, source: DwsTodoWriteSource) -> bool:
    actor, _, kind, command = _require_owner(conn, lease)
    return (kind == "private" and command == COMMAND
            and source.principal == Principal(lease.tenant, lease.installation, actor)
            and isinstance(source.credential_ref, UUID)
            and isinstance(source.access_token, str) and bool(source.access_token.strip())
            and _grant_current(conn, source.principal, source.credential_ref)
            and source.grant_is_current() is True)


def submit_dws_todo_mutation(conn, lease, source: DwsTodoWriteSource, plan: WritePlan, *, admitted: bool):
    """Reserve once, execute one DWS Todo MCP mutation, and record receipt for independent readback."""
    if admitted is not True or not _matches_mutation_plan(plan):
        return None
    with conn.transaction():
        if not _matches_private_dws_task(conn, lease, source):
            return None
    operation = reserve_write(conn, lease, plan)
    if operation is None:
        return None
    receipt = None
    if source.grant_is_current() is True:
        task_id = plan.arguments["taskId"]
        if plan.tool in (TODO_COMPLETE_TOOL, TODO_REOPEN_TOOL):
            st = source.update_done_status(source.principal, task_id, is_done=plan.arguments["isDone"])
        elif plan.tool == TODO_UPDATE_TOOL:
            st = source.update_task(
                source.principal, task_id,
                subject=plan.arguments["subject"],
                due_time=plan.arguments.get("dueTime"),
                priority=plan.arguments.get("priority"),
            )
        elif plan.tool == TODO_DELETE_TOOL:
            st = source.delete_task(source.principal, task_id)
        else:
            st = "denied"
        if st == "ok":
            receipt = task_id
    with conn.transaction():
        return operation if record_write_receipt(conn, lease, operation, receipt) else None


def verify_dws_todo_mutation_once(source: DwsTodoWriteSource, plan: WritePlan, receipt: str) -> WriteReadback | None:
    """Independently read back provider state via get_todo_detail and match against the confirmed plan."""
    if not _matches_mutation_plan(plan) or receipt != plan.resource:
        return None
    observed = source.get_detail(source.principal, receipt)
    if plan.tool == TODO_DELETE_TOOL:
        if observed.status == "not_found":
            return WriteReadback(receipt, todo_delete_plan(receipt))
        return None
    if observed.status != "ok" or observed.detail is None:
        return None
    detail = observed.detail
    if plan.tool == TODO_COMPLETE_TOOL:
        return WriteReadback(receipt, todo_done_plan(receipt, is_done=True)) if detail.done is True else None
    if plan.tool == TODO_REOPEN_TOOL:
        return WriteReadback(receipt, todo_done_plan(receipt, is_done=False)) if detail.done is False else None
    if plan.tool == TODO_UPDATE_TOOL:
        args = plan.arguments
        if detail.subject != args["subject"]:
            return None
        expected_due = args.get("dueTime")
        if expected_due is not None and detail.due_time != expected_due:
            return None
        expected_prio = args.get("priority")
        if expected_prio is not None and detail.priority != expected_prio:
            return None
        return WriteReadback(
            receipt,
            todo_update_plan(
                receipt, subject=detail.subject,
                due_time=detail.due_time if expected_due is not None else None,
                priority=detail.priority if expected_prio is not None else None,
            ),
        )
    return None


def verify_dws_todo_mutation(conn, lease, source: DwsTodoWriteSource, plan: WritePlan,
                             operation: UUID, *, admitted: bool) -> bool:
    """Bounded independent readback for one confirmed DWS Todo MCP mutation."""
    if admitted is not True or not _matches_mutation_plan(plan):
        return False
    with conn.transaction():
        if not _matches_private_dws_task(conn, lease, source):
            return False
        receipt = write_receipt_for_readback(conn, lease, plan, operation)
        if receipt is None or conn.execute("""
            UPDATE write_operations SET readback_attempts=readback_attempts+1
            WHERE operation_id=%s AND status='VERIFYING' AND readback_attempts<%s
            RETURNING operation_id
        """, (operation, MAX_READBACK_ATTEMPTS)).fetchone() is None:
            return False
    evidence = verify_dws_todo_mutation_once(source, plan, receipt)
    if evidence is None:
        return False
    with conn.transaction():
        if (not _matches_private_dws_task(conn, lease, source)
                or not record_write_readback(conn, lease, plan, operation, evidence)):
            return False
        finish_with_reply(conn, lease, template="todo_verified_v1")
    verified_write(lease, operation, plan.tool)
    return True
