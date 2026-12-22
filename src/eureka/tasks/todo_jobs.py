"""Resume a confirmed personal todo task with a trusted delegated resolver."""
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_todo_write import (
    is_dws_todo_mutation_plan, submit_dws_todo_mutation, verify_dws_todo_mutation,
)
from eureka.integrations.dingtalk.todo import (
    COMMAND, MAX_READBACK_ATTEMPTS, parse_todo_request, submit_personal_todo, verify_personal_todo,
)
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, requeue_after
from eureka.tasks.todo_confirmation import prepare_todo_confirmation
from eureka.tasks.write_operations import load_write_plan

_AGENT_DRAFT_PREFIX = "eureka-agent-todo-v1\n"


def bind_agent_todo_request(request: str, credential_ref: UUID) -> str:
    return f"{_AGENT_DRAFT_PREFIX}{credential_ref}\n{request}"


def _parse_queued_request(request):
    if not request.startswith(_AGENT_DRAFT_PREFIX):
        return parse_todo_request(request), None
    credential, payload = request.removeprefix(_AGENT_DRAFT_PREFIX).split("\n", 1)
    return parse_todo_request(payload), UUID(credential)


def _operation_state(conn, lease):
    row = conn.execute("""
        SELECT status, readback_attempts FROM write_operations
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key).fetchone()
    return row or (None, 0)


def _finish_unverified(conn, lease, status):
    if status in ("DISPATCHED", "VERIFYING", "UNKNOWN"):
        finish_with_reply(conn, lease, status="UNKNOWN", template="todo_unknown_v1")
    else:
        finish_with_reply(conn, lease, status="FAILED", template="todo_failed_v1")


def discard_expired_todo_requests(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.todo_requests
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))


def _prepare(conn, lease, source, subject, cipher, expected_ref):
    with conn.transaction():
        _require_owner(conn, lease)
        row = conn.execute("""
            DELETE FROM eureka_secrets.todo_requests
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
            RETURNING expires_at>clock_timestamp()
        """, lease.key).fetchone()
        if (row is None or not row[0] or source is None
                or (expected_ref is not None and source.credential_ref != expected_ref)):
            _finish_unverified(conn, lease, None)
            return
        try:
            with conn.transaction():
                prepare_todo_confirmation(conn, lease, source, subject, cipher)
        except (ValueError, PermissionError):
            _finish_unverified(conn, lease, None)


def process_todo_write(conn, tenant, installation, cipher, resolve_source, *, admitted, pilot_actor,
                       resolve_dws_source=None):
    if admitted is not True or not pilot_actor:
        return None
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo worker requires its own transactions")
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=COMMAND, seconds=60, actor=pilot_actor)
        if lease is None:
            return None
        status, attempts = _operation_state(conn, lease)
        principal = Principal(tenant, installation, lease.actor)
        subject = None
        expected_ref = None
        try:
            if status is None:
                draft = conn.execute("""
                    SELECT r.ciphertext, t.event_key FROM eureka_secrets.todo_requests r
                    JOIN tasks t USING (tenant_id,installation_id,task_id)
                    WHERE r.tenant_id=%s AND r.installation_id=%s AND r.task_id=%s
                      AND r.expires_at>clock_timestamp()
                """, lease.key).fetchone()
                if draft is not None:
                    subject, expected_ref = _parse_queued_request(
                        cipher.open_todo_request(principal, lease.task_id, draft[0]),
                    )
                    if "executors" in subject and not draft[1].startswith("model-todo:"):
                        raise PermissionError("todo executors require a resolved model handoff")
                recovered = None
            else:
                recovered = load_write_plan(conn, lease, cipher)
        except (PermissionError, ValueError):
            _finish_unverified(conn, lease, status)
            return lease.task_id
        if (recovered is None and subject is None) or attempts >= MAX_READBACK_ATTEMPTS:
            _finish_unverified(conn, lease, status)
            return lease.task_id
        grant_current = expected_ref is None or cipher.credential_is_current(conn, principal, expected_ref)

    if subject is not None:
        if subject.get("action") in ("complete", "reopen", "update", "delete"):
            source = resolve_dws_source(principal) if grant_current and resolve_dws_source else None
        elif not grant_current:
            source = None
        elif expected_ref is not None:
            source = resolve_source(principal, expected_ref=expected_ref)
        else:
            source = resolve_source(principal)
        _prepare(conn, lease, source, subject, cipher, expected_ref)
        return lease.task_id

    operation, plan = recovered
    use_dws = is_dws_todo_mutation_plan(plan)
    source = (resolve_dws_source(principal) if resolve_dws_source is not None else None) if use_dws else resolve_source(principal)
    if source is None:
        with conn.transaction():
            _finish_unverified(conn, lease, status)
        return lease.task_id
    if status == "CONFIRMED":
        if use_dws:
            submit_dws_todo_mutation(conn, lease, source, plan, admitted=True)
        else:
            submit_personal_todo(conn, lease, source, plan, admitted=True)
        with conn.transaction():
            status, attempts = _operation_state(conn, lease)
            if status != "VERIFYING":
                _finish_unverified(conn, lease, status)
                return lease.task_id

    verified = (
        verify_dws_todo_mutation(conn, lease, source, plan, operation, admitted=True)
        if use_dws
        else verify_personal_todo(conn, lease, source, plan, operation, admitted=True)
    )
    if not verified:
        with conn.transaction():
            state, attempts_now = _operation_state(conn, lease)
            if state == "VERIFYING" and attempts < attempts_now < MAX_READBACK_ATTEMPTS:
                requeue_after(conn, lease, seconds=10)
            else:
                _finish_unverified(conn, lease, state)
    return lease.task_id
