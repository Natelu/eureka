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
NONCE = re.compile(r"[A-Za-z0-9_-]{43}")


def prepare_calendar_confirmation(conn, lease, source, plan, credential_ref, cipher):
    """Return the exact confirmation message for the original private request."""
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
    return (
        f"请确认创建日程「{title}」\n"
        f"日历：本人主日历\n"
        f"开始：{body['start']['dateTime']}\n"
        f"结束：{body['end']['dateTime']}\n"
        f"时区：{body['start']['timeZone']}\n"
        "不会邀请其他人。请在 5 分钟内于本私聊回复：\n"
        f"{CONFIRM_COMMAND} {offer.operation_id} {offer.nonce}\n"
        "由 AI 代发"
    )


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
            return task_id
        return None
