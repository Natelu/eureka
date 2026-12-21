"""Candidate creation, readback, and org-list query for a self-owned DingTalk todo."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
from typing import Literal
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

import requests

from eureka.ops.collector import verified_write
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.reply import ORIGIN
from eureka.tasks.leases import _require_owner, finish_with_reply
from eureka.tasks.write_operations import (
    WritePlan, WriteReadback, _grant_current, record_write_readback, record_write_receipt,
    reserve_write, write_receipt_for_readback,
)

COMMAND = "todo_write"
TOOL = "todo.create"
PROVIDER = "dingtalk-open-api"
CREATE_PATH = "/v1.0/todo/users/me/personalTasks"
MAX_READBACK_ATTEMPTS = 3
MAX_LIST_PAGES = 3
PRIORITY_LABELS = {10: "较低", 20: "普通", 30: "紧急", 40: "非常紧急"}
ALLOWED_PRIORITIES = frozenset(PRIORITY_LABELS)
ALLOWED_REQUEST_KEYS = frozenset({"subject", "description", "due_time", "priority"})
MAX_TODO_EXECUTORS = 10
_RESOLVED_CREATE_KEYS = ALLOWED_REQUEST_KEYS | {"executors"}
ALLOWED_MUTATION_ACTIONS = frozenset({"complete", "reopen", "update", "delete"})
ALLOWED_MUTATION_REQUEST_KEYS = frozenset({
    "action", "task_id", "subject", "due_time", "priority",
    "original_subject", "original_due_time", "original_priority", "executor_count",
})
TIMESTAMP_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})")
MIN_DUE_TIME_MS = int(datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
MAX_DUE_TIME_MS = int(datetime(2100, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
BEIJING = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class TodoReadback:
    status: Literal["ok", "denied", "unavailable", "mismatch"]
    ref: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)
    done: bool | None = None
    description: str | None = field(default=None, repr=False)
    due_time: int | None = None
    priority: int | None = None


@dataclass(frozen=True)
class TodoItem:
    ref: str = field(repr=False)
    subject: str = field(repr=False)
    done: bool
    due_time: int | None = None
    priority: int | None = None


@dataclass(frozen=True)
class TodoListResult:
    status: Literal["ok", "no_match", "denied", "partial", "unavailable"]
    items: tuple[TodoItem, ...] = field(default=(), repr=False)
    coverage: Literal["org_only", "personal_org", "personal_org_delegated"] = "org_only"
    mcp_credential_ref: UUID | None = field(default=None, repr=False)


class TodoPageResults:
    """Combine pages without choosing between contradictory versions of a todo."""

    def __init__(self):
        self._by_ref: dict[str, TodoItem | None] = {}

    def add(self, item: TodoItem):
        if item.ref not in self._by_ref:
            self._by_ref[item.ref] = item
        elif self._by_ref[item.ref] != item:
            self._by_ref[item.ref] = None

    def result(self, *, complete, coverage="org_only") -> TodoListResult:
        items = tuple(item for item in self._by_ref.values() if item is not None)
        if not complete or len(items) != len(self._by_ref):
            return TodoListResult("partial", items, coverage=coverage)
        return TodoListResult("ok" if items else "no_match", items, coverage=coverage)


@dataclass(frozen=True)
class OwnTodoSource:
    principal: Principal
    union_id: str = field(repr=False)
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)

    def read_back(self, actor: Principal, receipt: str, expected_subject: str, *,
                  expected_description: str | None = None,
                  expected_due_time: int | None = None,
                  expected_priority: int | None = None,
                  expected_executor_ids: list[str] | None = None) -> TodoReadback:
        """Use the trusted receipt and confirmed fields, then independently verify their binding."""
        if actor != self.principal or self.grant_is_current() is not True:
            return TodoReadback("denied")
        if (not all(_identifier(value) for value in (*actor.scope, self.union_id, receipt))
                or not isinstance(expected_subject, str) or not expected_subject.strip()
                or not isinstance(self.access_token, str) or not self.access_token.strip()):
            return TodoReadback("mismatch")
        union_id, task_id = (quote(value, safe="") for value in (self.union_id, receipt))
        try:
            response = requests.get(
                f"{ORIGIN}/v1.0/todo/users/{union_id}/tasks/{task_id}",
                headers={"x-acs-dingtalk-access-token": self.access_token}, timeout=(3, 8), allow_redirects=False,
            )
            if response.status_code in (401, 403):
                return TodoReadback("denied")
            if response.status_code != 200:
                return TodoReadback("unavailable")
            body = response.json()
        except (ValueError, requests.RequestException):
            return TodoReadback("unavailable")
        if self.grant_is_current() is not True:
            return TodoReadback("denied")
        if not isinstance(body, dict):
            return TodoReadback("unavailable")
        participants = body.get("participantIds")
        try:
            expected_ids = [self.union_id] if expected_executor_ids is None else _validate_executor_ids(expected_executor_ids)
            expected_sorted = sorted(expected_ids)
            executors_ok = sorted(_validate_executor_ids(body.get("executorIds"))) == expected_sorted
            # DingTalk personalTasks may return [], [creator], or mirror the confirmed executors (with optional creator).
            allowed_participants = {
                (),
                (self.union_id,),
                tuple(expected_sorted),
                tuple(sorted({*expected_sorted, self.union_id})),
            }
            participants_ok = (
                isinstance(participants, list)
                and all(_identifier(p) for p in participants)
                and len(set(participants)) == len(participants)
                and tuple(sorted(participants)) in allowed_participants
            )
        except ValueError:
            executors_ok = False
            participants_ok = False
        tenant_id = body.get("tenantId")
        tenant_ok = (
            tenant_id == self.union_id if body.get("tenantType") == "user"
            else tenant_id in (None, "", actor.tenant)
        )
        if (body.get("id") != receipt or body.get("subject") != expected_subject
                or body.get("creatorId") != self.union_id or not executors_ok
                or not participants_ok or not tenant_ok
                or type(body.get("done")) is not bool):
            return TodoReadback("mismatch")
        observed_description = None
        if expected_description is not None:
            if body.get("description") != expected_description:
                return TodoReadback("mismatch")
            observed_description = expected_description
        observed_due_time = None
        if expected_due_time is not None:
            if type(body.get("dueTime")) is not int or body.get("dueTime") != expected_due_time:
                return TodoReadback("mismatch")
            observed_due_time = expected_due_time
        observed_priority = None
        if expected_priority is not None:
            if type(body.get("priority")) is not int or body.get("priority") != expected_priority:
                return TodoReadback("mismatch")
            observed_priority = expected_priority
        return TodoReadback(
            "ok", receipt, expected_subject, body["done"],
            description=observed_description, due_time=observed_due_time, priority=observed_priority,
        )

    def list_org_tasks(self, actor: Principal, *, is_done: bool | None = False) -> TodoListResult:
        """Read bounded organization todo cards visible to this exact delegated principal."""
        if actor != self.principal or self.grant_is_current() is not True:
            return TodoListResult("denied")
        if ((is_done is not None and type(is_done) is not bool)
                or not all(_identifier(value) for value in (*actor.scope, self.union_id))
                or not isinstance(self.access_token, str) or not self.access_token.strip()):
            return TodoListResult("unavailable")
        union_id = quote(self.union_id, safe="")
        url = f"{ORIGIN}/v1.0/todo/users/{union_id}/org/tasks/query"
        cursor = None
        seen_cursors: set[str] = set()
        items = TodoPageResults()
        for _ in range(MAX_LIST_PAGES):
            if self.grant_is_current() is not True:
                return TodoListResult("denied")
            payload: dict = {}
            if is_done is not None:
                payload["isDone"] = is_done
            if cursor is not None:
                payload["nextToken"] = cursor
            try:
                response = requests.post(
                    url, json=payload,
                    headers={"x-acs-dingtalk-access-token": self.access_token},
                    timeout=(3, 8), allow_redirects=False,
                )
                if response.status_code in (401, 403):
                    return TodoListResult("denied")
                if response.status_code != 200:
                    return TodoListResult("unavailable")
                body = response.json()
            except (ValueError, requests.RequestException):
                return TodoListResult("unavailable")
            if self.grant_is_current() is not True:
                return TodoListResult("denied")
            if not isinstance(body, dict):
                return TodoListResult("unavailable")
            cards = body.get("todoCards")
            if cards is None and isinstance(body.get("requestId"), str):
                cards = []
            if not isinstance(cards, list):
                return TodoListResult("unavailable")
            for card in cards:
                item = _parse_todo_card(card)
                if item is None:
                    return TodoListResult("unavailable")
                items.add(item)
            next_token = body.get("nextToken")
            if next_token in (None, ""):
                return items.result(complete=True)
            if not isinstance(next_token, str) or next_token in seen_cursors:
                return items.result(complete=False)
            seen_cursors.add(next_token)
            cursor = next_token
        return items.result(complete=False)


def _parse_todo_card(card) -> TodoItem | None:
    if not isinstance(card, dict):
        return None
    ref, subject, done = card.get("taskId"), card.get("subject"), card.get("isDone")
    if (not _identifier(ref) or not isinstance(subject, str) or not subject.strip()
            or type(done) is not bool):
        return None
    raw_due = card.get("dueTime")
    due_time = raw_due if type(raw_due) is int and MIN_DUE_TIME_MS <= raw_due <= MAX_DUE_TIME_MS else None
    raw_priority = card.get("priority")
    priority = raw_priority if type(raw_priority) is int and raw_priority in ALLOWED_PRIORITIES else None
    return TodoItem(ref=ref, subject=subject.strip(), done=done, due_time=due_time, priority=priority)


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 512 and value.strip() == value
            and value not in (".", "..") and all(character.isprintable() for character in value))


def _validate_executor_ids(values):
    if (not isinstance(values, list) or not 1 <= len(values) <= MAX_TODO_EXECUTORS
            or not all(_identifier(value) and not any(c.isspace() for c in value) for value in values)
            or len(set(values)) != len(values)):
        raise ValueError("invalid todo executor identities")
    return values


def _validate_executors(values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_TODO_EXECUTORS:
        raise ValueError("invalid todo executors")
    for item in values:
        if not isinstance(item, dict) or item.keys() != {"union_id", "name"}:
            raise ValueError("invalid todo executor")
        name = item["name"]
        if not isinstance(name, str) or not 1 <= len(name) <= 60 or not name.strip() or not name.isprintable():
            raise ValueError("invalid todo executor name")
    _validate_executor_ids([item["union_id"] for item in values])
    return values


def validate_todo_subject(subject):
    if (not isinstance(subject, str) or not 1 <= len(subject) <= 120
            or subject.strip() != subject or not subject.isprintable()):
        raise ValueError("invalid personal todo subject")


def _validate_description(value) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 1000
            or not value.strip() or not all(ch.isprintable() or ch == "\n" for ch in value)):
        raise ValueError("invalid personal todo description")
    return value.strip()


def _validate_due_time(value) -> int:
    if type(value) is int:
        ms = value
    elif isinstance(value, str) and TIMESTAMP_TEXT.fullmatch(value.strip()):
        try:
            dt = datetime.fromisoformat(value.strip())
        except ValueError:
            raise ValueError("invalid personal todo due_time") from None
        if dt.utcoffset() is None:
            raise ValueError("invalid personal todo due_time")
        ms = int(dt.astimezone(timezone.utc).timestamp() * 1000)
    else:
        raise ValueError("invalid personal todo due_time")
    if not MIN_DUE_TIME_MS <= ms <= MAX_DUE_TIME_MS:
        raise ValueError("invalid personal todo due_time")
    return ms


def _validate_priority(value) -> int:
    if type(value) is not int or value not in ALLOWED_PRIORITIES:
        raise ValueError("invalid personal todo priority")
    return value


def _parse_todo_mutation_request(payload: dict) -> dict:
    action = payload.get("action")
    if action not in ALLOWED_MUTATION_ACTIONS:
        raise ValueError("invalid todo mutation action")
    if not set(payload.keys()).issubset(ALLOWED_MUTATION_REQUEST_KEYS):
        raise ValueError("unexpected todo mutation request fields")
    task_id = payload.get("task_id")
    if not _identifier(task_id):
        raise ValueError("invalid todo task_id")
    original_subject = payload.get("original_subject")
    validate_todo_subject(original_subject)
    parsed: dict = {"action": action, "task_id": task_id, "original_subject": original_subject}
    if payload.get("original_due_time") is not None:
        parsed["original_due_time"] = _validate_due_time(payload["original_due_time"])
    if payload.get("original_priority") is not None:
        parsed["original_priority"] = _validate_priority(payload["original_priority"])
    if payload.get("executor_count") is not None:
        cnt = payload["executor_count"]
        if type(cnt) is not int or not 1 <= cnt <= 1000:
            raise ValueError("invalid todo executor_count")
        parsed["executor_count"] = cnt
    if action == "update":
        subject = payload.get("subject")
        validate_todo_subject(subject)
        parsed["subject"] = subject
        if payload.get("due_time") is not None:
            parsed["due_time"] = _validate_due_time(payload["due_time"])
        if payload.get("priority") is not None:
            parsed["priority"] = _validate_priority(payload["priority"])
        if (subject == original_subject
                and "due_time" not in parsed
                and "priority" not in parsed):
            raise ValueError("todo update requires at least one changed field")
    elif any(payload.get(k) is not None for k in ("subject", "due_time", "priority")):
        raise ValueError("unexpected update fields for non-update todo mutation")
    return parsed


def parse_todo_request(request: str) -> dict:
    """Parse either a legacy single-line subject or a structured JSON personal todo request."""
    if not isinstance(request, str) or not 1 <= len(request.encode()) <= 4096:
        raise ValueError("invalid personal todo request")
    if not request.startswith("{"):
        validate_todo_subject(request)
        return {"subject": request}
    try:
        payload = json.loads(request)
    except ValueError:
        raise ValueError("invalid personal todo request") from None
    if not isinstance(payload, dict):
        raise ValueError("invalid personal todo request")
    if "action" in payload and payload["action"] != "create":
        return _parse_todo_mutation_request(payload)
    create_payload = {k: v for k, v in payload.items() if k != "action"}
    if not create_payload.keys() <= _RESOLVED_CREATE_KEYS:
        raise ValueError("invalid personal todo request")
    subject = create_payload.get("subject")
    validate_todo_subject(subject)
    parsed: dict = {"subject": subject}
    if create_payload.get("description") is not None:
        parsed["description"] = _validate_description(create_payload["description"])
    if create_payload.get("due_time") is not None:
        parsed["due_time"] = _validate_due_time(create_payload["due_time"])
    if create_payload.get("priority") is not None:
        parsed["priority"] = _validate_priority(create_payload["priority"])
    if "executors" in create_payload:
        parsed["executors"] = _validate_executors(create_payload["executors"])
    return parsed


def serialize_todo_request(payload: dict) -> str:
    """Validate and serialize a personal todo create or mutation request."""
    if not isinstance(payload, dict):
        raise ValueError("invalid personal todo request")
    if "action" in payload and payload["action"] != "create":
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        parse_todo_request(text)
        return text
    create_payload = {k: v for k, v in payload.items() if k != "action"}
    if not create_payload.keys() <= _RESOLVED_CREATE_KEYS:
        raise ValueError("invalid personal todo request")
    if set(create_payload.keys()) == {"subject"}:
        subject = create_payload["subject"]
        validate_todo_subject(subject)
        if not subject.startswith("{"):
            return subject
    text = json.dumps(create_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    parse_todo_request(text)
    return text


def format_due_time_beijing(due_time_ms: int) -> str:
    dt = datetime.fromtimestamp(due_time_ms / 1000, tz=timezone.utc).astimezone(BEIJING)
    return dt.strftime("%Y-%m-%d %H:%M")


def personal_todo_plan(source, subject, *, description=None, due_time=None, priority=None, executor_ids=None):
    validate_todo_subject(subject)
    if not _identifier(source.union_id):
        raise ValueError("invalid personal todo owner")
    ids = [source.union_id] if executor_ids is None else sorted(_validate_executor_ids(executor_ids))
    args: dict = {"subject": subject, "executorIds": ids, "participantIds": []}
    if description is not None:
        args["description"] = _validate_description(description)
    if due_time is not None:
        args["dueTime"] = _validate_due_time(due_time)
    if priority is not None:
        args["priority"] = _validate_priority(priority)
    return WritePlan(TOOL, PROVIDER, source.union_id, args)


def _matches_private_task(conn, lease, source):
    actor, _, kind, command = _require_owner(conn, lease)
    return (kind == "private" and command == COMMAND
            and source.principal == Principal(lease.tenant, lease.installation, actor)
            and isinstance(source.credential_ref, UUID)
            and isinstance(source.access_token, str) and bool(source.access_token.strip())
            and _grant_current(conn, source.principal, source.credential_ref)
            and source.grant_is_current() is True)


def _matches_plan(source, plan):
    try:
        args = plan.arguments
        return plan == personal_todo_plan(
            source, args.get("subject"),
            description=args.get("description"),
            due_time=args.get("dueTime"),
            priority=args.get("priority"),
            executor_ids=args.get("executorIds"),
        )
    except (AttributeError, ValueError):
        return False


def submit_personal_todo(conn, lease, source, plan, *, admitted):
    """Reserve once, submit to the personal endpoint and preserve missing receipts as unknown."""
    if admitted is not True or not _matches_plan(source, plan):
        return None
    with conn.transaction():
        if not _matches_private_task(conn, lease, source):
            return None
    operation = reserve_write(conn, lease, plan)
    if operation is None:
        return None
    receipt = None
    if source.grant_is_current() is True:
        try:
            response = requests.post(
                ORIGIN + CREATE_PATH, json=plan.arguments,
                headers={"x-acs-dingtalk-access-token": source.access_token}, timeout=(3, 8), allow_redirects=False,
            )
            result = response.json() if response.status_code == 200 else None
            if isinstance(result, dict) and _identifier(result.get("taskId")):
                receipt = result["taskId"]
        except (ValueError, requests.RequestException):
            pass  # The provider may have accepted the write without returning a usable receipt.
    with conn.transaction():
        return operation if record_write_receipt(conn, lease, operation, receipt) else None


def verify_personal_todo(conn, lease, source, plan, operation, *, admitted):
    """Use the receipt and bounded read-only attempts before recording success."""
    if admitted is not True or not _matches_plan(source, plan):
        return False
    with conn.transaction():
        if not _matches_private_task(conn, lease, source):
            return False
        receipt = write_receipt_for_readback(conn, lease, plan, operation)
        if receipt is None or conn.execute("""
            UPDATE write_operations SET readback_attempts=readback_attempts+1
            WHERE operation_id=%s AND status='VERIFYING' AND readback_attempts<%s
            RETURNING operation_id
        """, (operation, MAX_READBACK_ATTEMPTS)).fetchone() is None:
            return False
    observed = source.read_back(
        source.principal, receipt, plan.arguments["subject"],
        expected_description=plan.arguments.get("description"),
        expected_due_time=plan.arguments.get("dueTime"),
        expected_priority=plan.arguments.get("priority"),
        expected_executor_ids=plan.arguments["executorIds"],
    )
    if observed.status != "ok":
        return False
    evidence = WriteReadback(
        observed.ref,
        personal_todo_plan(
            source, observed.subject,
            description=observed.description,
            due_time=observed.due_time,
            priority=observed.priority,
            executor_ids=plan.arguments["executorIds"],
        ),
    )
    with conn.transaction():
        if (not _matches_private_task(conn, lease, source)
                or not record_write_readback(conn, lease, plan, operation, evidence)):
            return False
        finish_with_reply(conn, lease, template="todo_verified_v1")
    verified_write(lease, operation, plan.tool)
    return True
