"""Persist and consume private write confirmation messages."""
import hashlib
import json
import re
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.tasks.write_operations import WriteConfirmation, WritePlan, confirm_write

NONCE = re.compile(r"[A-Za-z0-9_-]{43}")


def store_confirmation_message(conn, lease, principal, offer, message, cipher, *, task_command, template):
    # Keep the original physical table name so calendar rows survive an application rollback.
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_confirmation_messages (operation_id, ciphertext) VALUES (%s,%s)
    """, (offer.operation_id, cipher.seal_confirmation(task_command, principal, offer.operation_id, message)))
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref, conversation_kind, template)
        VALUES (%s,%s,%s,%s,'private',%s)
    """, (*lease.key, principal.actor, template))


def take_confirmation_entry(conn, principal, task_id, cipher, *, task_command):
    """Take a pending message and its write binding only while the operation remains confirmable."""
    row = conn.execute("""
        DELETE FROM eureka_secrets.calendar_confirmation_messages m
        USING write_operations w, tasks t, event_inbox e
        WHERE m.operation_id=w.operation_id
          AND (w.tenant_id,w.installation_id,w.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s AND w.task_id=%s
          AND w.actor_ref=e.actor_ref AND w.conversation_ref=e.conversation_ref
          AND e.conversation_kind='private' AND e.command=%s
          AND t.status='WAITING_CONFIRMATION' AND w.status='WAITING' AND w.expires_at>clock_timestamp()
        RETURNING m.operation_id, m.ciphertext, w.credential_ref, w.conversation_ref, w.plan_hash
    """, (*principal.scope, task_id, task_command)).fetchone()
    if row is None or not cipher.credential_is_current(conn, principal, row[2]):
        return None
    operation_id, ciphertext, _, conversation_ref, plan_hash = row
    return operation_id, conversation_ref, bytes(plan_hash), cipher.open_confirmation(task_command, principal, operation_id, ciphertext)


def take_confirmation_message(conn, principal, task_id, cipher, *, task_command):
    """Take a pending message only while its original private operation remains confirmable."""
    entry = take_confirmation_entry(conn, principal, task_id, cipher, task_command=task_command)
    return entry[3] if entry is not None else None


def accept_confirmation(conn, principal, conversation, command, cipher, *, verb, task_command, tool, provider):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("confirmation must own its transaction")
    allowed_tools = (tool,) if isinstance(tool, str) else tuple(tool)
    allowed_providers = (provider,) if isinstance(provider, str) else tuple(provider)
    fields = command.split()
    if len(fields) != 3 or fields[0] != verb or not NONCE.fullmatch(fields[2]):
        return None
    try:
        operation = UUID(fields[1])
    except ValueError:
        return None
    nonce = fields[2]
    with conn.transaction():
        row = conn.execute("""
            SELECT w.task_id, w.plan_hash, p.ciphertext
            FROM write_operations w JOIN eureka_secrets.write_plans p USING (operation_id)
            JOIN tasks t ON (w.tenant_id,w.installation_id,w.task_id)=(t.tenant_id,t.installation_id,t.task_id)
            JOIN event_inbox e ON (e.tenant_id,e.installation_id,e.event_key)=(t.tenant_id,t.installation_id,t.event_key)
            WHERE w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s AND w.conversation_ref=%s
              AND w.operation_id=%s AND w.confirmation_hash=%s AND w.status='WAITING'
              AND w.expires_at>clock_timestamp() AND p.expires_at>clock_timestamp()
              AND e.command=%s AND e.conversation_kind='private'
        """, (*principal.scope, conversation, operation, hashlib.sha256(nonce.encode()).digest(), task_command)).fetchone()
        if row is None:
            return None
        task_id, digest, ciphertext = row
        raw = cipher.open_write_plan(principal, operation, ciphertext)
        if hashlib.sha256(raw.encode()).digest() != digest:
            raise PermissionError("write confirmation plan does not match")
        plan = WritePlan(*json.loads(raw))
        if plan.tool not in allowed_tools or plan.provider not in allowed_providers:
            return None
        if confirm_write(conn, principal, conversation, plan, WriteConfirmation(operation, nonce)):
            return task_id
        return None
