"""Resume a confirmed personal todo task with a trusted delegated resolver."""
from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.todo import (
    COMMAND, MAX_READBACK_ATTEMPTS, submit_personal_todo, verify_personal_todo,
)
from eureka.tasks.leases import claim, finish_with_reply, requeue_after
from eureka.tasks.write_operations import load_write_plan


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


def process_todo_write(conn, tenant, installation, cipher, resolve_source, *, admitted, pilot_actor):
    if admitted is not True or not pilot_actor:
        return None
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo worker requires its own transactions")
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=COMMAND, seconds=60, actor=pilot_actor)
        if lease is None:
            return None
        status, attempts = _operation_state(conn, lease)
        try:
            recovered = load_write_plan(conn, lease, cipher)
        except PermissionError:
            _finish_unverified(conn, lease, status)
            return lease.task_id
        if recovered is None or attempts >= MAX_READBACK_ATTEMPTS:
            _finish_unverified(conn, lease, status)
            return lease.task_id

    operation, plan = recovered
    source = resolve_source(Principal(tenant, installation, lease.actor))
    if source is None:
        with conn.transaction():
            _finish_unverified(conn, lease, status)
        return lease.task_id
    if status == "CONFIRMED":
        submit_personal_todo(conn, lease, source, plan, admitted=True)
        with conn.transaction():
            status, attempts = _operation_state(conn, lease)
            if status != "VERIFYING":
                _finish_unverified(conn, lease, status)
                return lease.task_id

    if not verify_personal_todo(conn, lease, source, plan, operation, admitted=True):
        with conn.transaction():
            state, attempts_now = _operation_state(conn, lease)
            if state == "VERIFYING" and attempts < attempts_now < MAX_READBACK_ATTEMPTS:
                requeue_after(conn, lease, seconds=10)
            else:
                _finish_unverified(conn, lease, state)
    return lease.task_id
