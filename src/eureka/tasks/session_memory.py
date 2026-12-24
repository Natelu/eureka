"""Project short-lived, authorized private working memory into a bounded two-zone session view."""
from dataclasses import asdict
import json

from eureka.agent.session import DocumentQuery, MAX_LOOKBACK, ReadTurn, SessionView
from eureka.tasks.agent_model_steps import DelegationChanged
from eureka.tasks.leases import _require_owner
from eureka.tasks import memory_clear


def store_turn(conn, lease, principal, cipher, credential_ref, turn, template, *, card=False,
               verified_calendar=False):
    """Called in the same transaction as text staging, write handoff, or final card completion."""
    actor, chat, kind, command = _require_owner(conn, lease)
    if (actor != principal.actor or principal.scope[:2] != lease.key[:2]
            or kind != "private" or command != ("calendar_write" if verified_calendar else "model_query")):
        raise PermissionError("private session owner required")
    if verified_calendar:
        if turn.topic != "calendar_write" or template != "calendar_verified_v1" or card:
            raise PermissionError("verified calendar session turn required")
        row = conn.execute("""
            SELECT 1 FROM write_operations
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
              AND actor_ref=%s AND credential_ref=%s AND status='VERIFIED'
        """, (*lease.key, principal.actor, credential_ref)).fetchone()
        if not row:
            raise PermissionError("calendar reference requires verified write evidence")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    snapshot = asdict(turn)
    if snapshot["document_query"] is not None:
        query = snapshot["document_query"]
        metadata = {key: query.pop(key) for key in (
            "scope_verified", "displayed_count", "state_version",
        )}
        # Older workers unpack the nested query with DocumentQuery(**data).
        # Extra top-level metadata is ignored by their explicit ReadTurn loader.
        if metadata["state_version"] >= 2:
            snapshot["document_meta"] = metadata
    data = json.dumps([chat, str(credential_ref), template, snapshot])
    conn.execute("""
        INSERT INTO eureka_secrets.session_turns
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, card_accepted_at)
        VALUES (%s,%s,%s,%s,%s,CASE WHEN %s THEN clock_timestamp() END)
    """, (*lease.key, credential_ref, cipher.seal_session_turn(principal, lease.task_id, data), card))


def load_session(conn, lease, execution, cipher, caps):
    principal, ref = execution.principal, execution.credential_ref
    allowed = {
        "conversation": True,  # no business resource references
        "calendar": caps.calendar_enabled,
        "todos": caps.todo_read_enabled,
        "messages": caps.group_messages_enabled,
        "groups": caps.group_search_enabled,
        "documents": caps.doc_search_enabled,
        "contacts": caps.contact_search_enabled,
        "calendar_write": caps.calendar_write_enabled,
        "todo_write": caps.todo_write_enabled,
    }
    with conn.transaction():
        actor, chat, kind, command = _require_owner(conn, lease)
        if (principal.scope != (lease.tenant, lease.installation, actor)
                or kind != "private" or command != "model_query"):
            raise PermissionError("private session owner required")
        if not cipher.credential_is_current(conn, principal, ref):
            raise DelegationChanged("session requires current delegation")
        # Inspect up to MAX_LOOKBACK recent inbox entries in order. Fail closed on
        # delegation change, expiry, unknown state, or tampering; skip intermediate
        # non-memorized turns (e.g. clarifications/greetings) without dropping earlier
        # context, while strictly gating document `position` on `latest_is_contiguous`.
        rows = conn.execute(f"""
            WITH recent AS (
                SELECT t.tenant_id,t.installation_id,t.task_id,t.status,e.received_at,e.command
                FROM event_inbox e JOIN tasks t USING (tenant_id,installation_id,event_key)
                WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
                  AND e.command IN ('model_query','calendar_write') AND e.conversation_kind='private' AND e.received_at<%s
                  AND (e.command='model_query' OR EXISTS (SELECT 1 FROM eureka_secrets.session_turns st
                      WHERE (st.tenant_id,st.installation_id,st.task_id)=(t.tenant_id,t.installation_id,t.task_id)))
                  AND {memory_clear.after_latest_clear("e")}
                ORDER BY e.received_at DESC,t.task_id DESC LIMIT %s
            )
            SELECT r.task_id, r.status, s.ciphertext, s.credential_ref,
                   s.expires_at > clock_timestamp(), s.card_accepted_at, o.template, o.accepted_at,
                   EXISTS (SELECT 1 FROM eureka_secrets.message_context m
                           WHERE (m.tenant_id,m.installation_id,m.task_id,m.credential_ref)=
                                 (s.tenant_id,s.installation_id,s.task_id,s.credential_ref)
                             AND m.expires_at > clock_timestamp())
            FROM recent r
            LEFT JOIN eureka_secrets.session_turns s
              ON (s.tenant_id,s.installation_id,s.task_id)=(r.tenant_id,r.installation_id,r.task_id)
            LEFT JOIN reply_outbox o
              ON (o.tenant_id,o.installation_id,o.task_id)=(s.tenant_id,s.installation_id,s.task_id)
              AND s.card_accepted_at IS NULL AND o.destination_ref=%s AND o.conversation_kind='private'
              AND o.delivery_status IN ('ACCEPTED','DELIVERED')
              AND (r.command='model_query' OR o.template='calendar_verified_v1')
            ORDER BY r.received_at DESC,r.task_id DESC
        """, (*principal.scope, chat, execution.received_at, MAX_LOOKBACK, actor)).fetchall()
    turns = []
    latest_is_contiguous = True
    focus_open = True
    query_focus_index = None
    for idx, (task, task_status, sealed, stored_ref, not_expired, card_at, template, text_at, live_message) in enumerate(rows):
        if stored_ref is not None and stored_ref != ref:
            if idx == 0:
                latest_is_contiguous = False
            break
        if sealed is not None and not not_expired:
            if idx == 0:
                latest_is_contiguous = False
            break
        if task_status == "UNKNOWN":
            if idx == 0:
                latest_is_contiguous = False
            break
        accepted = card_at or text_at
        if task_status != "SUCCEEDED" or not sealed or not accepted or accepted >= execution.received_at:
            focus_open = False
            if idx == 0:
                latest_is_contiguous = False
            continue
        try:
            conversation, grant, expected, data = json.loads(cipher.open_session_turn(principal, task, sealed))
            if conversation != chat or grant != str(ref) or (not card_at and expected != template):
                if idx == 0:
                    latest_is_contiguous = False
                break
            if not allowed.get(data["topic"]):
                focus_open = False
                if idx == 0:
                    latest_is_contiguous = False
                continue
            document_meta = data.get("document_meta") or {}
            turn = ReadTurn(
                data["topic"],
                tuple(data.get("dates") or ()),
                data.get("done"),
                tuple(data.get("nodes") or ()),
                tuple(data.get("groups") or ()),
                data.get("summary") or "",
                tuple(tuple(row) for row in data.get("references", ()) if live_message or row[0] != "M"),
                DocumentQuery(
                    keyword=data["document_query"].get("keyword"),
                    folder=data["document_query"].get("folder"),
                    extensions=tuple(data["document_query"].get("extensions") or ()),
                    recent_mode=data["document_query"].get("recent_mode"),
                    coverage=data["document_query"].get("coverage", "ok"),
                    scope_verified=document_meta.get("scope_verified", data["document_query"].get(
                        "scope_verified",
                        not (data["document_query"].get("folder")
                             and data["document_query"].get("coverage") != "ok"),
                    )),
                    displayed_count=document_meta.get("displayed_count", data["document_query"].get("displayed_count", 0)),
                    state_version=document_meta.get("state_version", data["document_query"].get("state_version", 1)),
                )
                if data.get("document_query") else None,
                data.get("dialogue_relation") if data.get("dialogue_relation") in {"social", "meta"} else None,
            )
        except (PermissionError, ValueError, KeyError, TypeError):
            # An unauthenticated or tampered snapshot stops lookback immediately.
            if idx == 0:
                latest_is_contiguous = False
            break
        if focus_open:
            if turn.topic == "documents" and turn.document_query is not None:
                if turn.document_query.scope_verified:
                    query_focus_index = len(turns)
                focus_open = False
            elif turn.topic != "conversation" or turn.dialogue_relation not in {"social", "meta"}:
                focus_open = False
        turns.append((task, turn))
    return SessionView(tuple(turns), latest_is_contiguous=latest_is_contiguous,
                       query_focus_index=query_focus_index)


def resolve_document(conn, lease, execution, cipher, caps, session, position):
    """Revalidate after model latency. Never use a model-supplied resource ID."""
    current = load_session(conn, lease, execution, cipher, caps)
    if (current != session or not current.latest_is_contiguous
            or type(position) is not int or not 1 <= position <= current.document_count):
        return None
    return current.turns[0][1].nodes[position - 1]


def resolve_reference(conn, lease, execution, cipher, caps, conversation, key):
    """Re-read the accepted source after model latency. Never trust an ID in model arguments."""
    from eureka.agent.conversation import ConversationContext
    from eureka.agent.planner import PlanningFailed

    expected = conversation.references().get(key)
    current = ConversationContext(load_session(conn, lease, execution, cipher, caps))
    if expected is None or current.references().get(key) != expected:
        raise PlanningFailed("conversation reference expired or changed")
    return expected
