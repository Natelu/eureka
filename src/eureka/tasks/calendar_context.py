"""Resolve references to delivered calendar and video lists in the original private chat."""
import json
import re

from eureka.tasks.calendar_read_reply import displayed_calendar_order
from eureka.tasks.leases import _require_owner

_REFERENCE = re.compile(r"(?:刚才|刚刚|上一条)(?:的)?(?:那场|那个|那条|那次)(?:会|会议|日程|安排)")
_UPDATE = re.compile(r"推迟|延后|顺延|提前|改期|修改|改到|改成|挪到|移到|调整")


def refers_to_calendar_query(question: str) -> bool:
    return bool(_REFERENCE.search(question) and _UPDATE.search(question)
                and not question.rstrip().endswith(("吗", "?", "？"))
                and not any(word in question for word in ("不要", "不用", "别改")))


def store_calendar_context(conn, lease, principal, result, credential_ref, cipher, date_range):
    actor, _, kind, command = _require_owner(conn, lease)
    if actor != principal.actor or kind != "private" or command != "model_query":
        raise PermissionError("calendar context requires the original private requester")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    # An empty snapshot prevents a newer empty or incomplete result from reviving older candidates.
    refs = [event.ref for event in result.events] if result.status == "ok" and len(result.events) <= 10 else []
    ordered = displayed_calendar_order(result.events, date_range)
    # A filtered list may be referenced for details, never for calendar mutations.
    payload = json.dumps({
        "refs": [] if result.video_only else refs,
        "displayed_refs": [ev.ref for ev in ordered] if refs else [],
        "dates": [day.isoformat() for day in date_range],
    })
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_context
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, list_kind)
        VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT (tenant_id, installation_id, task_id) DO UPDATE
        SET ciphertext=EXCLUDED.ciphertext, stored_at=clock_timestamp()
        WHERE calendar_context.credential_ref=EXCLUDED.credential_ref
          AND calendar_context.list_kind IS NOT DISTINCT FROM EXCLUDED.list_kind
    """, (*lease.key, credential_ref, cipher.seal_calendar_context(principal, lease.task_id, payload),
          "video" if result.video_only else "calendar"))


def read_calendar_context(conn, lease, principal, credential_ref, cipher, *, for_display=False, list_kind=None):
    if list_kind is not None and (not for_display or list_kind not in {"video", "calendar"}):
        raise ValueError("explicit list types are only available for read references")
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if actor != principal.actor or kind != "private" or command != "model_query":
            raise PermissionError("calendar context requires the original private requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            return None
        row = conn.execute("""
            SELECT c.task_id, c.ciphertext, c.list_kind,
                   c.credential_ref=%s AND c.expires_at>clock_timestamp()
                   AND (%s::text IS NULL OR e.received_at > clock_timestamp()-interval '5 minutes')
                   AND t.status='SUCCEEDED',
                   CASE WHEN o.task_id IS NULL THEN c.stored_at < current_event.received_at
                        ELSE o.delivery_status IN ('ACCEPTED', 'DELIVERED')
                             AND o.destination_ref=e.actor_ref AND o.conversation_kind='private'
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
              AND (%s::text IS NULL OR c.list_kind=%s OR c.list_kind IS NULL)
              AND (s.calendar_context_task_id IS NULL OR s.calendar_context_task_id=c.task_id)
            ORDER BY e.received_at DESC, c.task_id DESC LIMIT 1
        """, (credential_ref, list_kind, lease.task_id, *principal.scope, conversation, list_kind, list_kind)).fetchone()
        if row is None:
            return None
        task_id, ciphertext, stored_kind, current, available_at_request = row
        if not current or available_at_request is not True or (list_kind is not None and stored_kind != list_kind):
            return None
        context = json.loads(cipher.open_calendar_context(principal, task_id, ciphertext))
        if not context["refs"] and not (for_display and context.get("displayed_refs")):
            return None
        conn.execute("""
            UPDATE eureka_secrets.agent_model_steps SET calendar_context_task_id=%s
            WHERE (tenant_id, installation_id, task_id, step_no)=(%s,%s,%s,1)
              AND calendar_context_task_id IS NULL
        """, (task_id, *lease.key))
        return context
