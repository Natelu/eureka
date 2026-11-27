"""Persist the send intent before attempting a non-idempotent robot reply."""
from psycopg.pq import TransactionStatus


def deliver_one(conn, tenant, installation, sender):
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
            SELECT o.task_id FROM reply_outbox o
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active AND o.delivery_status='PENDING'
            ORDER BY o.created_at, o.task_id LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """, scope).fetchone()
        if row is None:
            return False
        key = (*scope, row[0])
        conn.execute("""
            UPDATE reply_outbox SET delivery_status='SENDING', started_at=clock_timestamp()
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, key)
    # The committed SENDING marker survives a crash in the following transaction.
    with conn.transaction():
        target = conn.execute("""
            SELECT o.conversation_kind, o.destination_ref, i.active FROM reply_outbox o
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND delivery_status='SENDING'
            FOR UPDATE OF o FOR SHARE OF i
        """, key).fetchone()
        if target is None:
            return False
        status, receipt = sender.send_help(*target[:2]) if target[2] else ("FAILED", None)
        conn.execute("""
            UPDATE reply_outbox SET delivery_status=%s, process_query_key=%s
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, (status, receipt, *key))
    return True
