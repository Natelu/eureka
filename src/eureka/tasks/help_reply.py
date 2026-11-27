"""Finish one deterministic help task and queue its public reply atomically."""
from uuid import UUID

from psycopg import Connection
from psycopg.pq import TransactionStatus


def process_help(connection: Connection, tenant_id: str, installation_id: str) -> UUID | None:
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("worker requires its own transaction")
    with connection.transaction():
        row = connection.execute("""
            SELECT j.task_id, e.actor_ref, e.conversation_ref, e.conversation_kind
            FROM jobs j
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            JOIN installations i USING (tenant_id, installation_id)
            WHERE j.tenant_id = %s AND j.installation_id = %s AND i.active
              AND j.available_at <= now() AND t.status = 'QUEUED' AND e.command = 'help'
              AND e.conversation_kind IN ('private', 'group')
            ORDER BY j.available_at, j.task_id
            LIMIT 1 FOR UPDATE OF j, t SKIP LOCKED FOR SHARE OF i
        """, (tenant_id, installation_id)).fetchone()
        if row is None:
            return None
        task_id, actor, conversation, kind = row
        key = (tenant_id, installation_id, task_id)
        destination = actor if kind == "private" else conversation
        connection.execute("""
            INSERT INTO reply_outbox
                (tenant_id, installation_id, task_id, destination_ref, conversation_kind, template)
            VALUES (%s, %s, %s, %s, %s, 'help_v1')
        """, (*key, destination, kind))
        connection.execute("""
            UPDATE tasks SET status = 'SUCCEEDED'
            WHERE tenant_id = %s AND installation_id = %s AND task_id = %s
        """, key)
        connection.execute("""
            DELETE FROM jobs WHERE tenant_id = %s AND installation_id = %s AND task_id = %s
        """, key)
        return task_id
