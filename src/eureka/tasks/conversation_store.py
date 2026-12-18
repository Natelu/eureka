"""Private session storage. A sent reply is eligible only after platform acceptance."""
import json
import os

from psycopg import sql

from eureka.tasks.leases import _require_owner


def _limit(name, default, maximum):
    value = int(os.getenv("EUREKA_MEMORY_" + name, default))
    if not 1 <= value <= maximum:
        raise ValueError(f"invalid conversation memory {name}")
    return value


IDLE_MINUTES = _limit("IDLE_MINUTES", 30, 1440)
MAX_TURNS = _limit("MAX_TURNS", 10, 10)
TOKEN_BUDGET = _limit("TOKEN_BUDGET", 4000, 4000)


def clear_memory(conn, event, task_id):
    """Clear a newly inserted private control event under the inbox session lock."""
    scope = (event.tenant_id, event.installation_id, event.actor_ref, event.conversation_ref)
    for table in ("conversation_turns", "message_context", "calendar_context",
                  "document_context", "meeting_clarifications"):
        conn.execute(sql.SQL("""
            DELETE FROM eureka_secrets.{} c
            USING tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
            WHERE (c.tenant_id,c.installation_id,c.task_id)=(t.tenant_id,t.installation_id,t.task_id)
              AND (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
              AND e.conversation_kind='private' AND e.received_at <= (
                  SELECT received_at FROM event_inbox
                  WHERE tenant_id=e.tenant_id AND installation_id=e.installation_id AND event_key=%s
              )
        """).format(sql.Identifier(table)), (*scope, event.event_key))
    key = (*scope[:2], task_id)
    conn.execute("UPDATE tasks SET status='SUCCEEDED' WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)", key)
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id,installation_id,task_id,destination_ref,conversation_kind,template)
        VALUES (%s,%s,%s,%s,'private','memory_cleared_v1')
    """, (*key, event.actor_ref))


def _scope(conn, lease, principal):
    actor, conversation, kind, command = _require_owner(conn, lease)
    if principal.scope != (lease.tenant, lease.installation, actor) or kind != "private" or command != "model_query":
        raise PermissionError("private conversation owner required")
    return (*principal.scope, conversation)


def remember(conn, lease, principal, credential_ref, cipher, turn, *, card=False):
    """Stage outbox summaries atomically or record an already accepted final card."""
    scope = _scope(conn, lease, principal)
    if turn is None or not cipher.credential_is_current(conn, principal, credential_ref):
        return
    payload = json.dumps(turn, ensure_ascii=False, separators=(",", ":"))
    sealed = cipher.seal_conversation_turn(principal, lease.task_id, scope[-1], payload)
    inserted = conn.execute("""
        INSERT INTO eureka_secrets.conversation_turns
            (tenant_id,installation_id,task_id,credential_ref,ciphertext,card_accepted_at,expires_at)
        VALUES (%s,%s,%s,%s,%s,CASE WHEN %s THEN clock_timestamp() END,
                clock_timestamp()+make_interval(mins=>%s))
        ON CONFLICT DO NOTHING RETURNING task_id
    """, (*lease.key, credential_ref, sealed, card, IDLE_MINUTES)).fetchone()
    if inserted:
        conn.execute("""
            DELETE FROM eureka_secrets.conversation_turns c WHERE (tenant_id,installation_id,task_id) IN (
                SELECT t.tenant_id,t.installation_id,t.task_id
                FROM event_inbox e JOIN tasks t USING (tenant_id,installation_id,event_key)
                JOIN eureka_secrets.conversation_turns m USING (tenant_id,installation_id,task_id)
                WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
                  AND e.conversation_kind='private'
                ORDER BY e.received_at DESC,t.task_id DESC OFFSET %s
            )
        """, (*scope, MAX_TURNS))


def latest_delivered_turn(conn, lease, execution, cipher):
    """Resolve implicit context from the immediately preceding question."""
    principal = execution.principal
    with conn.transaction():
        scope = _scope(conn, lease, principal)
        conn.execute("SELECT eureka_secrets.lock_private_memory(%s,%s,%s,%s)", scope)
        if not cipher.credential_is_current(conn, principal, execution.credential_ref):
            return None
        row = conn.execute("""
            WITH previous AS (
                SELECT t.tenant_id,t.installation_id,t.task_id,t.status,e.actor_ref
                FROM event_inbox e JOIN tasks t USING (tenant_id,installation_id,event_key)
                WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
                  AND e.conversation_kind='private' AND e.command IN ('model_query','document_search')
                  AND e.received_at<%s
                ORDER BY e.received_at DESC,t.task_id DESC LIMIT 1
            )
            SELECT m.task_id,m.ciphertext
            FROM previous p JOIN eureka_secrets.conversation_turns m USING (tenant_id,installation_id,task_id)
            WHERE p.status='SUCCEEDED' AND m.credential_ref=%s AND m.expires_at>clock_timestamp()
              AND (m.card_accepted_at<%s OR EXISTS (
                  SELECT 1 FROM reply_outbox o
                  WHERE (o.tenant_id,o.installation_id,o.task_id)=(p.tenant_id,p.installation_id,p.task_id)
                    AND o.template IN ('calendar_read_v1','todo_read_v1','todo_read_mcp_v1')
                    AND o.destination_ref=p.actor_ref AND o.conversation_kind='private'
                    AND o.delivery_status IN ('ACCEPTED','DELIVERED') AND o.accepted_at<%s
              ))
        """, (*scope, execution.received_at, execution.credential_ref,
              execution.received_at, execution.received_at)).fetchone()
    if row is None:
        return None
    task_id, sealed = row
    payload = cipher.open_conversation_turn(principal, task_id, scope[-1], sealed)
    # UTF-8 bytes provide a conservative bound for the closed-vocabulary payload.
    return json.loads(payload) if len(payload.encode()) <= TOKEN_BUDGET else None


def discard_expired_turns(conn, tenant, installation):
    conn.execute("""
        DELETE FROM eureka_secrets.conversation_turns
        WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
    """, (tenant, installation))
