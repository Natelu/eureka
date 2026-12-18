"""Resolve explicit references to the latest delivered calendar query in this private chat."""
import json

from eureka.tasks.calendar_read_reply import displayed_calendar_refs
from eureka.tasks.leases import _require_owner
from eureka.tasks import memory_clear

def store_calendar_context(conn, lease, principal, result, credential_ref, cipher, date_range):
    actor, _, kind, command = _require_owner(conn, lease)
    if actor != principal.actor or kind != "private" or command != "model_query":
        raise PermissionError("calendar context requires the original private requester")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    # An empty snapshot prevents a newer empty or incomplete result from reviving older candidates.
    refs = [event.ref for event in result.events] if result.status == "ok" and len(result.events) <= 10 else []
    payload = json.dumps({
        "refs": refs, "dates": [day.isoformat() for day in date_range],
        "displayed_refs": displayed_calendar_refs(result, date_range),
    })
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_context
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
        ON CONFLICT (tenant_id, installation_id, task_id) DO UPDATE
        SET ciphertext=EXCLUDED.ciphertext, stored_at=clock_timestamp()
        WHERE calendar_context.credential_ref=EXCLUDED.credential_ref
    """, (*lease.key, credential_ref, cipher.seal_calendar_context(principal, lease.task_id, payload)))


def read_calendar_context(conn, lease, principal, credential_ref, cipher):
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if actor != principal.actor or kind != "private" or command != "model_query":
            raise PermissionError("calendar context requires the original private requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            return None
        row = conn.execute(f"""
            SELECT c.task_id, c.ciphertext, c.credential_ref=%s AND c.expires_at>clock_timestamp(),
                   CASE WHEN o.task_id IS NULL THEN c.stored_at < current_event.received_at
                        ELSE o.delivery_status IN ('ACCEPTED', 'DELIVERED')
                             AND o.accepted_at < current_event.received_at END
            FROM eureka_secrets.calendar_context c
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            LEFT JOIN reply_outbox o ON (o.tenant_id, o.installation_id, o.task_id) =
                (c.tenant_id, c.installation_id, c.task_id) AND o.template='calendar_read_v1'
            JOIN tasks current_task ON (current_task.tenant_id, current_task.installation_id, current_task.task_id) =
                (c.tenant_id, c.installation_id, %s)
            JOIN eureka_secrets.agent_model_steps s ON
                (s.tenant_id, s.installation_id, s.task_id) =
                (current_task.tenant_id, current_task.installation_id, current_task.task_id) AND s.step_no=1
            JOIN event_inbox current_event ON (current_event.tenant_id, current_event.installation_id, current_event.event_key) =
                (current_task.tenant_id, current_task.installation_id, current_task.event_key)
            WHERE c.tenant_id=%s AND c.installation_id=%s AND e.actor_ref=%s AND e.conversation_ref=%s
              AND e.conversation_kind='private' AND e.command='model_query'
              AND e.received_at < current_event.received_at
              AND {memory_clear.after_latest_clear("e")}
              AND (s.calendar_context_task_id IS NULL OR s.calendar_context_task_id=c.task_id)
            ORDER BY e.received_at DESC, c.task_id DESC LIMIT 1
        """, (credential_ref, lease.task_id, *principal.scope, conversation)).fetchone()
        if row is None:
            return None
        task_id, ciphertext, current, available_at_request = row
        if not current or available_at_request is not True:
            return None
        context = json.loads(cipher.open_calendar_context(principal, task_id, ciphertext))
        if not context["refs"]:
            return None
        conn.execute("""
            UPDATE eureka_secrets.agent_model_steps SET calendar_context_task_id=%s
            WHERE (tenant_id, installation_id, task_id, step_no)=(%s,%s,%s,1)
              AND calendar_context_task_id IS NULL
        """, (task_id, *lease.key))
        return context
