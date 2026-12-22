"""Trusted service operations for delegated grants and their task bindings."""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.tasks.leases import claim, finish_with_reply


@dataclass(frozen=True)
class Principal:
    tenant: str
    installation: str
    actor: str

    @property
    def scope(self):
        return self.tenant, self.installation, self.actor


def _hash(value):
    return hashlib.sha256(value.encode()).digest()


def _redirect_hash(redirect_uri):
    uri = urlsplit(redirect_uri)
    if uri.scheme != "https" or not uri.hostname or uri.username or uri.password or uri.fragment:
        raise ValueError("invalid configured redirect URI")
    return _hash(redirect_uri)


def _lock_installation(conn, principal, *, require_active=True):
    if not all(isinstance(part, str) and part.strip() for part in principal.scope):
        raise PermissionError("invalid principal")
    row = conn.execute("""
        SELECT active FROM installations WHERE tenant_id=%s AND installation_id=%s FOR UPDATE
    """, principal.scope[:2]).fetchone()
    if row is None or (require_active and not row[0]):
        raise PermissionError("installation unavailable")


def _require_idle(conn):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("grant transition requires its own transaction")


def begin_authorization(conn, principal, task_id, redirect_uri):
    """Issue or replace a short-lived state for the original requester."""
    _require_idle(conn)
    key = (*principal.scope[:2], task_id)
    with conn.transaction():
        _lock_installation(conn, principal)
        task = conn.execute("""
            SELECT e.actor_ref, t.status FROM tasks t JOIN event_inbox e
              USING (tenant_id, installation_id, event_key)
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s FOR UPDATE OF t
        """, key).fetchone()
        if task is None or task[0] != principal.actor or task[1] not in ("QUEUED", "WAITING_AUTH"):
            raise PermissionError("task unavailable for authorization")
        return _issue_state(conn, principal, task_id, redirect_uri)


def _issue_state(conn, principal, task_id, redirect_uri):
    state = secrets.token_urlsafe(32)
    key = (*principal.scope[:2], task_id)
    conn.execute("""
        DELETE FROM eureka_secrets.oauth_reply_states WHERE state_hash IN (
            SELECT state_hash FROM oauth_states WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        )
    """, key)
    conn.execute("""
        UPDATE tasks SET status='WAITING_AUTH' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, key)
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", key)
    conn.execute("""
        INSERT INTO oauth_states (tenant_id, installation_id, task_id, actor_ref, redirect_hash,
                                 state_hash, expires_at)
        VALUES (%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '5 minutes')
        ON CONFLICT (tenant_id, installation_id, task_id) DO UPDATE SET
          state_hash=excluded.state_hash, redirect_hash=excluded.redirect_hash, expires_at=excluded.expires_at
    """, (*key, principal.actor, _redirect_hash(redirect_uri), _hash(state)))
    return state


def issue_next_authorization(conn, tenant, installation, redirect_uri, seal_state):
    """Issue a private invitation and place it in the outbox in one transaction."""
    _require_idle(conn)
    with conn.transaction():
        enabled = conn.execute("""
            SELECT active FROM installations WHERE tenant_id=%s AND installation_id=%s FOR UPDATE
        """, (tenant, installation)).fetchone()
        if enabled != (True,):
            return False
        conn.execute("""
            WITH expired AS (
                DELETE FROM oauth_states WHERE tenant_id=%s AND installation_id=%s
                  AND expires_at<=clock_timestamp() RETURNING tenant_id, installation_id, task_id
            )
            UPDATE tasks t SET status='EXPIRED' FROM expired e
            WHERE (t.tenant_id,t.installation_id,t.task_id)=(e.tenant_id,e.installation_id,e.task_id)
              AND t.status='WAITING_AUTH'
        """, (tenant, installation))
        row = conn.execute("""
            SELECT t.task_id, e.actor_ref FROM jobs j
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            WHERE j.tenant_id=%s AND j.installation_id=%s AND j.available_at<=clock_timestamp()
              AND t.status='QUEUED' AND e.command='authorize' AND e.conversation_kind='private'
            ORDER BY j.available_at, t.task_id LIMIT 1 FOR UPDATE OF j, t SKIP LOCKED
        """, (tenant, installation)).fetchone()
        if row is None:
            return False
        task_id, actor = row
        principal = Principal(tenant, installation, actor)
        state = _issue_state(conn, principal, task_id, redirect_uri)
        conn.execute("INSERT INTO eureka_secrets.oauth_reply_states VALUES (%s,%s)",
                     (_hash(state), seal_state(principal, task_id, state)))
        conn.execute("""
            INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref,
                                      conversation_kind, template)
            VALUES (%s,%s,%s,%s,'private','authorize_v1')
        """, (tenant, installation, task_id, actor))
        return True


def pending_principal(conn, tenant, installation, state, redirect_uri):
    """Reject unknown callbacks before exchanging a code with the platform."""
    _require_idle(conn)
    if not isinstance(state, str) or len(state) != 43 or not state.isascii():
        raise PermissionError("invalid authorization state")
    with conn.transaction():
        row = conn.execute("""
            SELECT s.actor_ref FROM oauth_states s
            JOIN installations i USING (tenant_id, installation_id)
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active
              AND t.status='WAITING_AUTH' AND s.state_hash=%s AND s.redirect_hash=%s
              AND s.expires_at>clock_timestamp()
        """, (tenant, installation, _hash(state), _redirect_hash(redirect_uri))).fetchone()
        if row is None:
            raise PermissionError("invalid or expired authorization")
        return Principal(tenant, installation, row[0])


def complete_authorization(conn, verified_principal, state, redirect_uri, credential_ref: UUID,
                           expires_at: datetime, *, sealed_token: bytes | None = None,
                           sealed_refresh: bytes | None = None):
    """Called only after provider-side subject verification and secure credential storage."""
    _require_idle(conn)
    if not isinstance(credential_ref, UUID) or expires_at.tzinfo is None:
        raise ValueError("expected opaque credential reference and timezone-aware expiry")
    principal = verified_principal
    with conn.transaction():
        _lock_installation(conn, principal)
        row = conn.execute("""
            DELETE FROM oauth_states WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
              AND state_hash=%s AND redirect_hash=%s AND expires_at>clock_timestamp()
              AND %s::timestamptz>clock_timestamp() RETURNING task_id
        """, (*principal.scope, _hash(state), _redirect_hash(redirect_uri), expires_at)).fetchone()
        if row is None:
            raise PermissionError("invalid or expired authorization")
        key = (*principal.scope[:2], row[0])
        queued = conn.execute("""
            UPDATE tasks t SET status=CASE WHEN e.command='authorize' THEN 'SUCCEEDED' ELSE 'QUEUED' END
            FROM event_inbox e
            WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND t.status='WAITING_AUTH'
              AND (e.tenant_id, e.installation_id, e.event_key)=(t.tenant_id, t.installation_id, t.event_key)
            RETURNING t.status, e.event_key
        """, key).fetchone()
        if queued is None:
            raise PermissionError("task no longer waiting")
        conn.execute("""
            DELETE FROM eureka_secrets.delegated_tokens WHERE credential_ref IN (
                SELECT credential_ref FROM personal_grants
                WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
            )
        """, principal.scope)
        conn.execute("""
            INSERT INTO personal_grants
                (tenant_id, installation_id, actor_ref, credential_ref, expires_at, idle_expires_at)
            VALUES (%s,%s,%s,%s,%s,clock_timestamp()+interval '2 hours')
            ON CONFLICT (tenant_id, installation_id, actor_ref) DO UPDATE SET
              credential_ref=excluded.credential_ref, expires_at=excluded.expires_at,
              idle_expires_at=excluded.idle_expires_at
        """, (*principal.scope, credential_ref, expires_at))
        if sealed_token is not None:
            conn.execute("""
                INSERT INTO eureka_secrets.delegated_tokens
                    (credential_ref, sealed_token, sealed_refresh_token)
                VALUES (%s,%s,%s)
            """, (credential_ref, sealed_token, sealed_refresh))
        if queued[0] == "QUEUED":
            conn.execute("INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)", key)
        elif isinstance(queued[1], str) and queued[1].startswith("auto-auth:"):
            try:
                origin_task_id = UUID(queued[1][len("auto-auth:"):])
            except ValueError:
                origin_task_id = None
            if origin_task_id is not None:
                resumed = conn.execute("""
                    UPDATE tasks t SET status='QUEUED'
                    FROM event_inbox e
                    WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s
                      AND t.status='WAITING_AUTH'
                      AND (e.tenant_id, e.installation_id, e.event_key)=(t.tenant_id, t.installation_id, t.event_key)
                      AND e.actor_ref=%s AND e.command='model_query' AND e.conversation_kind='private'
                    RETURNING t.task_id
                """, (*principal.scope[:2], origin_task_id, principal.actor)).fetchone()
                if resumed is not None:
                    conn.execute("""
                        INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)
                        ON CONFLICT DO NOTHING
                    """, (*principal.scope[:2], origin_task_id))
    return row[0]


def record_personal_activity(conn, principal: Principal, *, credential_ref: UUID | None = None) -> bool:
    """Extend an unexpired grant in the transaction that admits a new user action."""
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise ValueError("personal activity requires the inbound transaction")
    row = conn.execute("""
        UPDATE personal_grants
        SET idle_expires_at=GREATEST(idle_expires_at, clock_timestamp()+interval '2 hours')
        WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
          AND idle_expires_at>clock_timestamp()
          AND (%s::uuid IS NULL OR credential_ref=%s)
        RETURNING credential_ref
    """, (*principal.scope, credential_ref, credential_ref)).fetchone()
    return row is not None


def discard_expired_personal_grants(conn, tenant, installation):
    """Remove idle grants and their encrypted tokens once their deadline has passed."""
    with conn.transaction():
        # Match the OAuth callback and revoke lock order before cascading to token rows.
        expired = conn.execute("""
            SELECT 1 FROM installations i WHERE tenant_id=%s AND installation_id=%s AND active
              AND EXISTS (
                SELECT 1 FROM personal_grants g WHERE g.tenant_id=i.tenant_id
                  AND g.installation_id=i.installation_id AND g.idle_expires_at<=clock_timestamp()
              ) FOR UPDATE OF i
        """, (tenant, installation)).fetchone()
        if expired is None:
            return
        conn.execute("""
            DELETE FROM personal_grants WHERE tenant_id=%s AND installation_id=%s
              AND idle_expires_at<=clock_timestamp()
        """, (tenant, installation))


def refresh_personal_grant(conn, principal: Principal, expected_ref: UUID, new_expires_at: datetime,
                           *, sealed_token: bytes, sealed_refresh: bytes | None = None) -> bool:
    """Persist rotated tokens only while the exact grant is still active; never resurrect a revoked grant."""
    _require_idle(conn)
    if not isinstance(expected_ref, UUID) or new_expires_at.tzinfo is None:
        raise ValueError("expected opaque credential reference and timezone-aware expiry")
    with conn.transaction():
        _lock_installation(conn, principal)
        row = conn.execute("""
            UPDATE personal_grants SET expires_at=%s
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
              AND credential_ref=%s AND %s::timestamptz>clock_timestamp()
              AND idle_expires_at>clock_timestamp()
            RETURNING credential_ref
        """, (new_expires_at, *principal.scope, expected_ref, new_expires_at)).fetchone()
        if row is None:
            return False
        updated = conn.execute("""
            UPDATE eureka_secrets.delegated_tokens
            SET sealed_token=%s, sealed_refresh_token=COALESCE(%s, sealed_refresh_token)
            WHERE credential_ref=%s
            RETURNING credential_ref
        """, (sealed_token, sealed_refresh, expected_ref)).fetchone()
        return updated is not None


def revoke(conn, principal):
    _require_idle(conn)
    with conn.transaction():
        _lock_installation(conn, principal, require_active=False)
        _revoke_locked(conn, principal)


def process_revocation(conn, tenant, installation):
    """Clear the original requester's grant and queue the acknowledgment atomically."""
    _require_idle(conn)
    with conn.transaction():
        # Take the exclusive installation lock before taking job locks. OAuth
        # callbacks and credential use already serialize on that installation.
        pending = conn.execute("""
            SELECT 1 FROM installations i
            WHERE i.tenant_id=%s AND i.installation_id=%s AND i.active AND EXISTS (
                SELECT 1 FROM jobs j
                JOIN tasks t USING (tenant_id, installation_id, task_id)
                JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE j.tenant_id=i.tenant_id AND j.installation_id=i.installation_id
                  AND e.command='revoke' AND e.conversation_kind='private'
            ) FOR UPDATE OF i
        """, (tenant, installation)).fetchone()
        if pending is None:
            return None
        lease = claim(conn, tenant, installation, command="revoke")
        if lease is None:
            return None
        _revoke_locked(conn, Principal(tenant, installation, lease.actor))
        finish_with_reply(conn, lease, template="revoked_v1")
        return lease.task_id


def _revoke_locked(conn, principal):
    conn.execute("""
        WITH revoked AS (
            DELETE FROM oauth_states WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
            RETURNING tenant_id, installation_id, task_id
        )
        UPDATE tasks t SET status='CANCELLED' FROM revoked r
        WHERE (t.tenant_id,t.installation_id,t.task_id)=(r.tenant_id,r.installation_id,r.task_id)
          AND t.status='WAITING_AUTH'
    """, principal.scope)
    conn.execute("""
        WITH cancelled AS (
            UPDATE tasks t SET status='CANCELLED' FROM event_inbox e
            WHERE (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
              AND t.tenant_id=%s AND t.installation_id=%s AND e.actor_ref=%s
              AND e.command='authorize' AND t.status='QUEUED'
            RETURNING t.tenant_id, t.installation_id, t.task_id
        )
        DELETE FROM jobs j USING cancelled c
        WHERE (j.tenant_id,j.installation_id,j.task_id)=(c.tenant_id,c.installation_id,c.task_id)
    """, principal.scope)
    conn.execute("DELETE FROM personal_grants WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s",
                 principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.calendar_requests q USING tasks t, event_inbox e
        WHERE (q.tenant_id,q.installation_id,q.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND q.tenant_id=%s AND q.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.todo_requests q USING tasks t, event_inbox e
        WHERE (q.tenant_id,q.installation_id,q.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND q.tenant_id=%s AND q.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.document_payloads p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.calendar_context p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.calendar_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.todo_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.contact_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.write_plans p USING write_operations w
        WHERE p.operation_id=w.operation_id AND w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.confirmation_cards c USING write_operations w
        WHERE c.operation_id=w.operation_id AND w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM eureka_secrets.batch_selection_payloads p USING batch_selections b
        WHERE p.batch_id=b.batch_id AND b.tenant_id=%s AND b.installation_id=%s AND b.actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM public.mcp_oauth_states
        WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
    """, principal.scope)
    conn.execute("""
        DELETE FROM public.mcp_grants
        WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
    """, principal.scope)
