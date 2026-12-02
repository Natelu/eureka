"""Persist the send intent before attempting a non-idempotent robot reply."""
from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import TEMPLATE_AUTHORIZE_TODO_MCP
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_READ_REPLY, take_calendar_reply
from eureka.tasks.calendar_confirmation import TEMPLATE as CALENDAR_CONFIRMATION
from eureka.tasks.document_jobs import TEMPLATE as DOCUMENT_REPLY, take_document_reply
from eureka.tasks.private_confirmation import take_confirmation_message
from eureka.tasks.todo_confirmation import TEMPLATE as TODO_CONFIRMATION
from eureka.tasks.todo_read_reply import TEMPLATE as TODO_READ_REPLY, take_todo_reply

OUTCOMES = {
    "calendar_failed_v1": ("calendar_write", "FAILED"),
    "calendar_unknown_v1": ("calendar_write", "UNKNOWN"),
    "todo_failed_v1": ("todo_write", "FAILED"),
    "todo_unknown_v1": ("todo_write", "UNKNOWN"),
}


def deliver_one(conn, tenant, installation, sender, *, invite=None, todo_mcp_invite=None, profile_enabled=False,
                calendar_confirmation_cipher=None, calendar_pilot_actor=None,
                todo_confirmation_cipher=None, todo_pilot_actor=None, todo_mcp_actor=None,
                document_pilot=None, oauth=None, calendar_read_actor=None):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("delivery requires its own transactions")
    scope = (tenant, installation)
    with conn.transaction():
        conn.execute("""
            UPDATE reply_outbox SET delivery_status='UNKNOWN'
            WHERE tenant_id=%s AND installation_id=%s AND delivery_status='SENDING'
              AND (started_at IS NULL OR started_at < now() - interval '2 minutes')
        """, scope)
        row = conn.execute("""
            SELECT o.task_id, o.template FROM reply_outbox o
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active AND o.delivery_status='PENDING'
              AND (o.template<>%s OR (%s AND (%s::text IS NULL OR o.destination_ref=%s)))
              AND (o.template<>%s OR (%s AND o.destination_ref=%s))
              AND (o.template<>%s OR o.destination_ref=%s)
            ORDER BY o.created_at, o.task_id, o.template LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """, (*scope, CALENDAR_CONFIRMATION, calendar_confirmation_cipher is not None,
              calendar_pilot_actor, calendar_pilot_actor, TODO_CONFIRMATION, todo_confirmation_cipher is not None,
              todo_pilot_actor, DOCUMENT_REPLY, document_pilot.actor if document_pilot else None)).fetchone()
        if row is None:
            return False
        key = (*scope, *row)
        conn.execute("""
            UPDATE reply_outbox SET delivery_status='SENDING', started_at=clock_timestamp()
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
        """, key)
    # The committed SENDING marker survives a crash in the following transaction.
    with conn.transaction():
        target = conn.execute("""
            SELECT o.conversation_kind, o.destination_ref, i.active, o.template FROM reply_outbox o
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
              AND delivery_status='SENDING'
            FOR UPDATE OF o FOR SHARE OF i
        """, key).fetchone()
        if target is None:
            return False
        kind, destination, active, template = target
        status, receipt = "FAILED", None
        if active and template == "help_v1":
            status, receipt = sender.send_help(kind, destination)
        elif active and kind == "private" and template == "revoked_v1":
            bound = conn.execute("""
                SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.actor_ref=%s
                  AND e.command='revoke' AND e.conversation_kind='private' AND t.status='SUCCEEDED'
            """, (*key[:3], destination)).fetchone()
            if bound is not None:
                status, receipt = sender.send_revocation(destination)
        elif active and kind == "private" and profile_enabled and template.startswith("profile_"):
            status, receipt = sender.send_profile_result(destination, template)
        elif (active and kind == "private" and template == CALENDAR_READ_REPLY
              and oauth is not None and destination == calendar_read_actor):
            try:
                message = take_calendar_reply(conn, Principal(tenant, installation, destination), row[0], oauth.cipher)
            except PermissionError:
                message = None
            if message is not None:
                status, receipt = sender.send_calendar_read_result(destination, message)
        elif (active and kind == "private" and template == TODO_READ_REPLY
              and oauth is not None and destination in {todo_pilot_actor, todo_mcp_actor}):
            try:
                message = take_todo_reply(conn, Principal(tenant, installation, destination), row[0], oauth.cipher)
            except PermissionError:
                message = None
            if message is not None:
                status, receipt = sender.send_todo_read_result(destination, message)
        elif active and kind == "private" and template == DOCUMENT_REPLY and document_pilot is not None:
            if destination == document_pilot.actor:
                try:
                    message = take_document_reply(conn, Principal(tenant, installation, destination),
                                                  row[0], document_pilot, oauth)
                except PermissionError:
                    message = None
                if message is not None:
                    status, receipt = sender.send_document_reply(destination, message)
        elif active and kind == "private" and template in (CALENDAR_CONFIRMATION, TODO_CONFIRMATION):
            calendar = template == CALENDAR_CONFIRMATION
            cipher = calendar_confirmation_cipher if calendar else todo_confirmation_cipher
            try:
                message = take_confirmation_message(conn, Principal(tenant, installation, destination),
                                                    row[0], cipher,
                                                    task_command="calendar_write" if calendar else "todo_write")
            except PermissionError:
                message = None
            if message is not None:
                send = sender.send_calendar_confirmation if calendar else sender.send_todo_confirmation
                status, receipt = send(destination, message)
        elif active and kind == "private" and template == "calendar_verified_v1":
            verified = conn.execute("""
                SELECT 1 FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
                WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                  AND w.actor_ref=%s AND w.status='VERIFIED' AND t.status='SUCCEEDED'
            """, (*key[:3], destination)).fetchone()
            if verified is not None:
                status, receipt = sender.send_calendar_verified(destination)
        elif active and kind == "private" and template == "todo_verified_v1":
            verified = conn.execute("""
                SELECT 1 FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
                JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE w.tenant_id=%s AND w.installation_id=%s AND w.task_id=%s
                  AND w.actor_ref=%s AND e.actor_ref=w.actor_ref AND e.command='todo_write'
                  AND e.conversation_kind='private' AND w.status='VERIFIED' AND t.status='SUCCEEDED'
            """, (*key[:3], destination)).fetchone()
            if verified is not None:
                status, receipt = sender.send_todo_verified(destination)
        elif active and kind == "private" and template in OUTCOMES:
            command, task_status = OUTCOMES[template]
            bound = conn.execute("""
                SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                LEFT JOIN write_operations w USING (tenant_id, installation_id, task_id)
                WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.actor_ref=%s
                  AND e.command=%s AND e.conversation_kind='private' AND t.status=%s
                  AND ((t.status='FAILED' AND w.dispatch_lease IS NULL)
                    OR (t.status='UNKNOWN'
                        AND w.status IN ('DISPATCHED','VERIFYING','UNKNOWN') AND w.dispatch_lease IS NOT NULL))
            """, (*key[:3], destination, command, task_status)).fetchone()
            if bound is not None:
                send = sender.send_calendar_outcome if command == "calendar_write" else sender.send_todo_outcome
                status, receipt = send(destination, template)
        elif active and kind == "private" and template == "authorize_v1" and invite is not None:
            try:
                status, receipt = invite(conn, Principal(tenant, installation, destination), row[0])
            except PermissionError:
                # Consumed, expired, revoked or undecryptable state cannot be sent.
                pass
        elif active and kind == "private" and template == TEMPLATE_AUTHORIZE_TODO_MCP and todo_mcp_invite is not None:
            try:
                status, receipt = todo_mcp_invite(conn, Principal(tenant, installation, destination), row[0])
            except PermissionError:
                pass
        conn.execute("""
            UPDATE reply_outbox SET delivery_status=%s, process_query_key=%s
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
        """, (status, receipt, *key))
    return True


def verify_one(conn, tenant, installation, sender):
    """Query an accepted receipt at most three times; never resubmit the message."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("verification requires its own transaction")
    with conn.transaction():
        row = conn.execute("""
            SELECT o.task_id, o.template, o.conversation_kind, o.destination_ref, o.process_query_key
            FROM reply_outbox o JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active
              AND o.delivery_status='ACCEPTED' AND o.process_query_key IS NOT NULL
              AND o.verification_count < 3 AND o.next_verification_at <= now()
            ORDER BY o.next_verification_at, o.task_id
            LIMIT 1 FOR UPDATE OF o SKIP LOCKED FOR SHARE OF i
        """, (tenant, installation)).fetchone()
        if row is None:
            return False
        confirmed = sender.read_confirmed(*row[2:])
        conn.execute("""
            UPDATE reply_outbox SET verification_count=verification_count+1,
                next_verification_at=clock_timestamp() + (verification_count+1) * interval '5 minutes',
                delivery_status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
        """, ("DELIVERED" if confirmed else "ACCEPTED", tenant, installation, *row[:2]))
        return True
