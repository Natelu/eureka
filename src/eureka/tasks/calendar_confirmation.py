"""Prepare and consume an explicitly enabled private calendar confirmation."""
import hashlib
import json
import re
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_write import PROVIDER, TOOL, _request_body
from eureka.tasks.calendar_jobs import COMMAND
from eureka.tasks.leases import _require_owner
from eureka.tasks.write_operations import WriteConfirmation, WritePlan, confirm_write, offer_write

CONFIRM_COMMAND = "/confirm-calendar"
TEMPLATE = "calendar_confirmation_v1"
NONCE = re.compile(r"[A-Za-z0-9_-]{43}")


def prepare_calendar_confirmation(conn, lease, source, plan, credential_ref, cipher):
    """Persist the private confirmation and its outbox intent in the task transaction."""
    actor, _, kind, command = _require_owner(conn, lease)
    if (kind != "private" or command != COMMAND
            or source.principal != Principal(lease.tenant, lease.installation, actor)
            or source.grant_is_current() is not True):
        raise PermissionError("calendar confirmation requires the original private task")
    body = _request_body(source, plan)
    title = body["summary"]
    if any(not character.isprintable() for character in title):
        raise ValueError("calendar title must be one printable line")
    offer = offer_write(conn, lease, plan, credential_ref, cipher)
    message = (
        f"请确认创建日程「{title}」\n"
        f"日历：本人主日历\n"
        f"开始：{body['start']['dateTime']}\n"
        f"结束：{body['end']['dateTime']}\n"
        f"时区：{body['start']['timeZone']}\n"
        "不会邀请其他人。请在 5 分钟内于本私聊回复：\n"
        f"{CONFIRM_COMMAND} {offer.operation_id} {offer.nonce}\n"
        "由 AI 代发"
    )
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_confirmation_messages (operation_id, ciphertext) VALUES (%s,%s)
    """, (offer.operation_id, cipher.seal_calendar_confirmation(source.principal, offer.operation_id, message)))
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref, conversation_kind, template)
        VALUES (%s,%s,%s,%s,'private',%s)
    """, (*lease.key, actor, TEMPLATE))


def take_confirmation_message(conn, principal, task_id, cipher):
    """Take a pending message only while its original private operation remains confirmable."""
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
        RETURNING m.operation_id, m.ciphertext, w.credential_ref
    """, (*principal.scope, task_id, COMMAND)).fetchone()
    if row is None or not cipher.credential_is_current(conn, principal, row[2]):
        return None
    return cipher.open_calendar_confirmation(principal, row[0], row[1])


def accept_calendar_confirmation(conn, principal, conversation, command, cipher):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("confirmation must own its transaction")
    fields = command.split()
    if len(fields) != 3 or fields[0] != CONFIRM_COMMAND or not NONCE.fullmatch(fields[2]):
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
        """, (*principal.scope, conversation, operation, hashlib.sha256(nonce.encode()).digest(), COMMAND)).fetchone()
        if row is None:
            return None
        task_id, digest, ciphertext = row
        raw = cipher.open_write_plan(principal, operation, ciphertext)
        if hashlib.sha256(raw.encode()).digest() != digest:
            raise PermissionError("write confirmation plan does not match")
        plan = WritePlan(*json.loads(raw))
        if (plan.tool, plan.provider) != (TOOL, PROVIDER):
            return None
        if confirm_write(conn, principal, conversation, plan, WriteConfirmation(operation, nonce)):
            conn.execute("DELETE FROM eureka_secrets.calendar_confirmation_messages WHERE operation_id=%s",
                         (operation,))
            return task_id
        return None
