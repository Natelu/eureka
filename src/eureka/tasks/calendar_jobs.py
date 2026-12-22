"""Run one confirmed private calendar job with a server-side binding resolver."""
from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_write import (
    _request_body, calendar_delete_plan, calendar_participant_plan, calendar_update_plan, calendar_write_plan,
    submit_calendar_write, verify_calendar_write,
)
from eureka.tasks.calendar_confirmation import prepare_calendar_confirmation
from eureka.tasks.calendar_request import COMMAND, parse_queued_calendar_request
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, requeue_after
from eureka.tasks.write_operations import load_write_plan

MAX_READBACK_ATTEMPTS = 3


def _park(conn, lease, status):
    if status in ("FAILED", "UNKNOWN"):
        finish_with_reply(conn, lease, status=status, template=f"calendar_{status.lower()}_v1")
        return
    if status == "QUEUED":
        requeue_after(conn, lease, seconds=10)
        return
    _require_owner(conn, lease)
    conn.execute("UPDATE tasks SET status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                 (status, *lease.key))
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)


def discard_expired_calendar_requests(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.calendar_requests
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))


def _propose(conn, lease, principal, arguments, cipher, resolve_source, expected_ref):
    if expected_ref is None:
        source = resolve_source(principal, None)
    else:
        source = resolve_source(principal, None, expected_ref=expected_ref)
    with conn.transaction():
        _require_owner(conn, lease)
        pending = conn.execute("""
            DELETE FROM eureka_secrets.calendar_requests
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
            RETURNING expires_at>clock_timestamp()
        """, lease.key).fetchone()
        if pending is None:
            _park(conn, lease, "FAILED")
        elif not pending[0]:
            _park(conn, lease, "EXPIRED")
        elif (source is None or source.credential_ref is None
              or (expected_ref is not None and source.credential_ref != expected_ref)):
            _park(conn, lease, "FAILED")
        else:
            try:
                with conn.transaction():
                    req = dict(arguments)
                    action = req.pop("action", "create")
                    preview_context = {
                        k: req.pop(k) for k in ("original_summary", "original_time_text", "original_location", "freebusy_note")
                        if k in req
                    }
                    if action == "delete":
                        plan = calendar_delete_plan(source, event_id=req["event_id"],
                                                    meeting_guard=req.get("meeting_guard"))
                    elif action in ("add_attendees", "remove_attendees"):
                        plan = calendar_participant_plan(source, action=action, **req)
                    elif action == "update":
                        plan = calendar_update_plan(source, **req)
                    else:
                        plan = calendar_write_plan(source, **req)
                    prepare_calendar_confirmation(
                        conn, lease, source, plan, source.credential_ref, cipher,
                        preview_context=preview_context or None,
                    )
            except (PermissionError, ValueError):
                _park(conn, lease, "FAILED")


def process_calendar_write(conn, tenant, installation, cipher, resolve_source, *, pilot_actor=None, session_cipher=None):
    """Prepare a private proposal or resume a confirmed job with a verified calendar binding."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("calendar worker requires its own transactions")
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=COMMAND, seconds=60, actor=pilot_actor)
        if lease is None:
            return None
        row = conn.execute("""
            SELECT status FROM write_operations WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, lease.key).fetchone()
        status = row[0] if row else None
        recovered = None
        if status is not None:
            try:
                recovered = load_write_plan(conn, lease, cipher)
            except PermissionError:
                # The task still owns the lease, but cannot recover the encrypted plan.
                _park(conn, lease, "UNKNOWN" if status in ("DISPATCHED", "VERIFYING", "UNKNOWN") else "FAILED")
                return lease.task_id
        principal = Principal(tenant, installation, lease.actor)
        arguments = None
        expected_ref = None
        if status is None:
            draft = conn.execute("""
                SELECT CASE WHEN expires_at>clock_timestamp() THEN ciphertext END
                FROM eureka_secrets.calendar_requests WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
            """, lease.key).fetchone()
            if draft is not None:
                if draft[0] is None:
                    _park(conn, lease, "EXPIRED")
                    return lease.task_id
                try:
                    arguments, expected_ref = parse_queued_calendar_request(
                        cipher.open_calendar_request(principal, lease.task_id, draft[0]),
                    )
                except (PermissionError, ValueError):
                    _park(conn, lease, "FAILED")
                    return lease.task_id
        if recovered is None and arguments is None:
            _park(conn, lease, "UNKNOWN" if status in ("DISPATCHED", "VERIFYING", "UNKNOWN") else "FAILED")
            return lease.task_id

    if arguments is not None:
        _propose(conn, lease, principal, arguments, cipher, resolve_source, expected_ref)
        return lease.task_id
    operation_id, plan = recovered
    source = resolve_source(principal, plan)
    try:
        if source is None or source.principal != principal:
            raise ValueError("missing authorized calendar binding")
        _request_body(source, plan)
    except ValueError:
        with conn.transaction():
            _park(conn, lease, "UNKNOWN" if status == "VERIFYING" else "FAILED")
        return lease.task_id

    if status == "CONFIRMED" and submit_calendar_write(conn, lease, source, plan) is None:
        with conn.transaction():
            state, = conn.execute("SELECT status FROM write_operations WHERE operation_id=%s",
                                  (operation_id,)).fetchone()
            _park(conn, lease, "FAILED" if state == "CONFIRMED" else "UNKNOWN")
        return lease.task_id

    with conn.transaction():
        _require_owner(conn, lease)
        attempt = conn.execute("""
            UPDATE write_operations SET readback_attempts=readback_attempts+1
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND operation_id=%s
              AND status='VERIFYING' AND readback_attempts<%s
            RETURNING readback_attempts
        """, (*lease.key, operation_id, MAX_READBACK_ATTEMPTS)).fetchone()
        if attempt is None:
            _park(conn, lease, "UNKNOWN")
            return lease.task_id

    if not verify_calendar_write(conn, lease, source, plan, operation_id,
                                 session_cipher=session_cipher):
        with conn.transaction():
            _park(conn, lease, "QUEUED" if attempt[0] < MAX_READBACK_ATTEMPTS else "UNKNOWN")
    return lease.task_id
