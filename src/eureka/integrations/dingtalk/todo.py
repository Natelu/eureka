"""Candidate creation and readback for a self-owned DingTalk personal todo."""
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import requests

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


@dataclass(frozen=True)
class TodoReadback:
    status: Literal["ok", "denied", "unavailable", "mismatch"]
    ref: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)
    done: bool | None = None


@dataclass(frozen=True)
class OwnTodoSource:
    principal: Principal
    union_id: str = field(repr=False)
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)

    def read_back(self, actor: Principal, receipt: str, expected_subject: str) -> TodoReadback:
        """Use the trusted receipt and confirmed subject, then independently verify their binding."""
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
        if (body.get("id") != receipt or body.get("subject") != expected_subject
                or body.get("creatorId") != self.union_id or body.get("executorIds") != [self.union_id]
                or body.get("participantIds") != [] or body.get("tenantId") not in (None, "", actor.tenant)
                or type(body.get("done")) is not bool):
            return TodoReadback("mismatch")
        return TodoReadback("ok", receipt, expected_subject, body["done"])


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 512 and value.strip() == value
            and value not in (".", "..") and all(character.isprintable() for character in value))


def validate_todo_subject(subject):
    if (not isinstance(subject, str) or not 1 <= len(subject) <= 120
            or subject.strip() != subject or not subject.isprintable()):
        raise ValueError("invalid personal todo subject")


def personal_todo_plan(source, subject):
    validate_todo_subject(subject)
    if not _identifier(source.union_id):
        raise ValueError("invalid personal todo owner")
    return WritePlan(TOOL, PROVIDER, source.union_id, {
        "subject": subject, "executorIds": [source.union_id], "participantIds": [],
    })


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
        return plan == personal_todo_plan(source, plan.arguments.get("subject"))
    except ValueError:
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
    observed = source.read_back(source.principal, receipt, plan.arguments["subject"])
    if observed.status != "ok":
        return False
    evidence = WriteReadback(observed.ref, personal_todo_plan(source, observed.subject))
    with conn.transaction():
        if (not _matches_private_task(conn, lease, source)
                or not record_write_readback(conn, lease, plan, operation, evidence)):
            return False
        finish_with_reply(conn, lease, template="todo_verified_v1")
        return True
