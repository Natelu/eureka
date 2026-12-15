"""Project short-lived, authorized private read receipts into a bounded session view."""
from dataclasses import asdict
import json

from eureka.agent.session import ReadTurn, SessionView, WINDOW
from eureka.tasks.agent_model_steps import DelegationChanged
from eureka.tasks.leases import _require_owner


def store_turn(conn, lease, principal, cipher, credential_ref, turn, template, *, card=False):
    """Called in the same transaction as text staging or final card completion."""
    actor, chat, kind, command = _require_owner(conn, lease)
    if (actor != principal.actor or principal.scope[:2] != lease.key[:2]
            or kind != "private" or command != "model_query"):
        raise PermissionError("private session owner required")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    data = json.dumps([chat, str(credential_ref), template, asdict(turn)])
    conn.execute("""
        INSERT INTO eureka_secrets.session_turns
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, card_accepted_at)
        VALUES (%s,%s,%s,%s,%s,CASE WHEN %s THEN clock_timestamp() END)
    """, (*lease.key, credential_ref, cipher.seal_session_turn(principal, lease.task_id, data), card))


def load_session(conn, lease, execution, cipher, caps):
    principal, ref = execution.principal, execution.credential_ref
    allowed = {"calendar": caps.calendar_enabled, "todos": caps.todo_read_enabled,
               "messages": caps.group_messages_enabled, "documents": caps.doc_search_enabled}
    with conn.transaction():
        actor, chat, kind, command = _require_owner(conn, lease)
        if (principal.scope != (lease.tenant, lease.installation, actor)
                or kind != "private" or command != "model_query"):
            raise PermissionError("private session owner required")
        if not cipher.credential_is_current(conn, principal, ref):
            raise DelegationChanged("session requires current delegation")
        # Select consecutive inbox entries BEFORE filtering their receipts. Never
        # silently fall back to an older list across a missing/failed newer turn.
        rows = conn.execute("""
            WITH recent AS (
                SELECT t.tenant_id,t.installation_id,t.task_id,t.status,e.received_at
                FROM event_inbox e JOIN tasks t USING (tenant_id,installation_id,event_key)
                WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
                  AND e.command='model_query' AND e.conversation_kind='private' AND e.received_at<%s
                ORDER BY e.received_at DESC,t.task_id DESC LIMIT %s
            )
            SELECT r.task_id,s.ciphertext,s.card_accepted_at,o.template,o.accepted_at
            FROM recent r
            LEFT JOIN eureka_secrets.session_turns s
              ON (s.tenant_id,s.installation_id,s.task_id)=(r.tenant_id,r.installation_id,r.task_id)
              AND r.status='SUCCEEDED' AND s.credential_ref=%s AND s.expires_at>clock_timestamp()
            LEFT JOIN reply_outbox o
              ON (o.tenant_id,o.installation_id,o.task_id)=(s.tenant_id,s.installation_id,s.task_id)
              AND s.card_accepted_at IS NULL AND o.destination_ref=%s AND o.conversation_kind='private'
              AND o.delivery_status IN ('ACCEPTED','DELIVERED')
            ORDER BY r.received_at DESC,r.task_id DESC
        """, (*principal.scope, chat, execution.received_at, WINDOW, ref, actor)).fetchall()
    turns = []
    for task, sealed, card_at, template, text_at in rows:
        accepted = card_at or text_at
        if not sealed or not accepted or accepted >= execution.received_at:
            break
        try:
            conversation, grant, expected, data = json.loads(cipher.open_session_turn(principal, task, sealed))
            if (conversation != chat or grant != str(ref) or (not card_at and expected != template)
                    or not allowed.get(data["topic"])):
                break
            turn = ReadTurn(
                data["topic"],
                tuple(data.get("dates") or ()),
                data.get("done"),
                tuple(data.get("nodes") or ()),
                tuple(data.get("groups") or ()),
                data.get("summary") or "",
            )
        except (PermissionError, ValueError, KeyError, TypeError):
            # An unauthenticated snapshot cannot supply even a topic hint.
            break
        turns.append((task, turn))
    return SessionView(tuple(turns))


def resolve_document(conn, lease, execution, cipher, caps, session, position):
    """Revalidate after model latency. Never use a model-supplied resource ID."""
    current = load_session(conn, lease, execution, cipher, caps)
    if current != session or type(position) is not int or not 1 <= position <= current.document_count:
        return None
    return current.turns[0][1].nodes[position - 1]
