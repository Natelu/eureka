"""Trusted service operations for delegated grants and their task bindings."""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from psycopg.pq import TransactionStatus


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
    redirect_hash = _redirect_hash(redirect_uri)
    state = secrets.token_urlsafe(32)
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
        """, (*key, principal.actor, redirect_hash, _hash(state)))
    return state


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
                           expires_at: datetime, *, sealed_token: bytes | None = None):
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
            UPDATE tasks SET status='QUEUED' WHERE tenant_id=%s AND installation_id=%s
              AND task_id=%s AND status='WAITING_AUTH' RETURNING task_id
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
            INSERT INTO personal_grants VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (tenant_id, installation_id, actor_ref) DO UPDATE SET
              credential_ref=excluded.credential_ref, expires_at=excluded.expires_at
        """, (*principal.scope, credential_ref, expires_at))
        if sealed_token is not None:
            conn.execute("INSERT INTO eureka_secrets.delegated_tokens VALUES (%s,%s)",
                         (credential_ref, sealed_token))
        conn.execute("INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)", key)
    return row[0]


def revoke(conn, principal):
    _require_idle(conn)
    with conn.transaction():
        _lock_installation(conn, principal, require_active=False)
        conn.execute("DELETE FROM oauth_states WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s",
                     principal.scope)
        conn.execute("DELETE FROM personal_grants WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s",
                     principal.scope)
