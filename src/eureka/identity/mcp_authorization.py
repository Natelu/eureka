"""Per-user OAuth 2.1 PKCE state and encrypted grant lifecycle for MCP channels."""
import base64
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import secrets
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal, _lock_installation

PROVIDER_TODO_MCP = "todo_mcp"
COMMAND_AUTHORIZE_TODO_MCP = "authorize_todo_mcp"
TEMPLATE_AUTHORIZE_TODO_MCP = "authorize_todo_mcp_v1"


@dataclass(frozen=True)
class ActiveMcpGrant:
    principal: Principal
    credential_ref: UUID = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: datetime | None = None


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def issue_next_mcp_authorization(conn, tenant: str, installation: str, *, provider: str,
                                 redirect_uri: str, cipher, command: str = COMMAND_AUTHORIZE_TODO_MCP,
                                 template: str = TEMPLATE_AUTHORIZE_TODO_MCP) -> UUID | None:
    """Claim one private MCP authorization task, issue PKCE state, and enqueue the invite."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("MCP authorization issuance requires its own transaction")
    if not isinstance(redirect_uri, str) or not redirect_uri.strip():
        raise ValueError("redirect_uri is required")
    with conn.transaction():
        row = conn.execute("""
            SELECT j.task_id, e.actor_ref, e.conversation_ref
            FROM jobs j
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            JOIN installations i USING (tenant_id, installation_id)
            WHERE j.tenant_id=%s AND j.installation_id=%s AND i.active
              AND t.status='QUEUED' AND e.command=%s AND e.conversation_kind='private'
              AND j.available_at<=clock_timestamp()
            ORDER BY j.available_at, j.task_id LIMIT 1
            FOR UPDATE OF j SKIP LOCKED
        """, (tenant, installation, command)).fetchone()
        if row is None:
            return None
        task_id, actor, conversation = row
        principal = Principal(tenant, installation, actor)
        _lock_installation(conn, principal)
        conn.execute("""
            DELETE FROM public.mcp_oauth_states
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND provider=%s
        """, (*principal.scope, provider))
        state = secrets.token_urlsafe(32)
        verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        state_hash = _digest(state)
        conn.execute("""
            INSERT INTO public.mcp_oauth_states
                (tenant_id, installation_id, provider, state_hash, actor_ref, task_id, redirect_hash, expires_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '5 minutes')
        """, (tenant, installation, provider, state_hash, actor, task_id, _digest(redirect_uri)))
        conn.execute("""
            INSERT INTO eureka_secrets.mcp_oauth_pending (state_hash, sealed_state, sealed_verifier)
            VALUES (%s,%s,%s)
        """, (state_hash, cipher.seal_mcp_state(principal, task_id, state),
              cipher.seal_mcp_verifier(principal, task_id, verifier)))
        conn.execute("""
            UPDATE tasks SET status='WAITING_AUTHORIZATION'
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, (tenant, installation, task_id))
        conn.execute("""
            DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, (tenant, installation, task_id))
        conn.execute("""
            INSERT INTO reply_outbox
                (tenant_id, installation_id, task_id, conversation_kind, destination_ref, template)
            VALUES (%s,%s,%s,'private',%s,%s)
            ON CONFLICT DO NOTHING
        """, (tenant, installation, task_id, actor, template))
        return task_id


def read_pending_mcp_invitation(conn, principal: Principal, task_id: UUID, *, provider: str,
                                redirect_uri: str, cipher) -> tuple[str, str]:
    """Return (state, code_challenge) for a valid pending private MCP authorization task."""
    row = conn.execute("""
        SELECT s.state_hash, p.sealed_state, p.sealed_verifier
        FROM public.mcp_oauth_states s
        JOIN eureka_secrets.mcp_oauth_pending p USING (state_hash)
        JOIN installations i USING (tenant_id, installation_id)
        WHERE s.tenant_id=%s AND s.installation_id=%s AND s.actor_ref=%s
          AND s.provider=%s AND s.task_id=%s AND s.redirect_hash=%s
          AND i.active AND s.expires_at>clock_timestamp()
    """, (*principal.scope, provider, task_id, _digest(redirect_uri))).fetchone()
    if row is None:
        raise PermissionError("MCP authorization invitation is no longer valid")
    state = cipher.open_mcp_state(principal, task_id, row[1])
    if _digest(state) != row[0]:
        raise PermissionError("MCP authorization invitation state changed")
    verifier = cipher.open_mcp_verifier(principal, task_id, row[2])
    return state, pkce_challenge(verifier)


def lookup_pending_mcp_state(conn, tenant: str, installation: str, *, provider: str,
                             state: str, redirect_uri: str, cipher) -> tuple[Principal, UUID, str]:
    """Validate an incoming callback state before network token exchange and return (principal, task_id, verifier)."""
    if not isinstance(state, str) or not 16 <= len(state) <= 256:
        raise PermissionError("invalid MCP authorization state")
    with conn.transaction():
        row = conn.execute("""
            SELECT s.actor_ref, s.task_id, p.sealed_state, p.sealed_verifier
            FROM public.mcp_oauth_states s
            JOIN eureka_secrets.mcp_oauth_pending p USING (state_hash)
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN installations i USING (tenant_id, installation_id)
            WHERE s.tenant_id=%s AND s.installation_id=%s AND s.provider=%s
              AND s.state_hash=%s AND s.redirect_hash=%s
              AND i.active AND t.status='WAITING_AUTHORIZATION'
              AND s.expires_at>clock_timestamp()
        """, (tenant, installation, provider, _digest(state), _digest(redirect_uri))).fetchone()
    if row is None:
        raise PermissionError("MCP authorization state is invalid or expired")
    principal = Principal(tenant, installation, row[0])
    task_id = row[1]
    stored_state = cipher.open_mcp_state(principal, task_id, row[2])
    if not secrets.compare_digest(stored_state, state):
        raise PermissionError("MCP authorization state mismatch")
    verifier = cipher.open_mcp_verifier(principal, task_id, row[3])
    return principal, task_id, verifier


def complete_mcp_authorization(conn, principal: Principal, *, provider: str, state: str,
                               redirect_uri: str, credential_ref: UUID, expires_at: datetime,
                               sealed_access: bytes, sealed_refresh: bytes | None) -> UUID:
    """Atomically consume the one-time PKCE state and persist encrypted MCP tokens."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("MCP authorization completion requires its own transaction")
    with conn.transaction():
        _lock_installation(conn, principal)
        row = conn.execute("""
            DELETE FROM public.mcp_oauth_states
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND provider=%s
              AND state_hash=%s AND redirect_hash=%s AND expires_at>clock_timestamp()
            RETURNING task_id
        """, (*principal.scope, provider, _digest(state), _digest(redirect_uri))).fetchone()
        if row is None:
            raise PermissionError("MCP authorization state already consumed or expired")
        task_id = row[0]
        updated_task = conn.execute("""
            UPDATE tasks SET status='SUCCEEDED'
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
              AND status='WAITING_AUTHORIZATION'
            RETURNING task_id
        """, (*principal.scope[:2], task_id)).fetchone()
        if updated_task is None:
            raise PermissionError("MCP authorization task is no longer waiting")
        conn.execute("""
            DELETE FROM public.mcp_grants
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND provider=%s
        """, (*principal.scope, provider))
        conn.execute("""
            INSERT INTO public.mcp_grants
                (tenant_id, installation_id, actor_ref, provider, credential_ref, expires_at)
            VALUES (%s,%s,%s,%s,%s,%s)
        """, (*principal.scope, provider, credential_ref, expires_at))
        conn.execute("""
            INSERT INTO eureka_secrets.mcp_tokens (credential_ref, sealed_access_token, sealed_refresh_token)
            VALUES (%s,%s,%s)
        """, (credential_ref, sealed_access, sealed_refresh))
        return task_id


def read_active_mcp_grant(conn, principal: Principal, *, provider: str, cipher) -> ActiveMcpGrant | None:
    """Read the user's current MCP grant (may be expired if a refresh token is still available)."""
    with conn.transaction():
        row = conn.execute("""
            SELECT g.credential_ref, g.expires_at, t.sealed_access_token, t.sealed_refresh_token
            FROM public.mcp_grants g
            JOIN installations i USING (tenant_id, installation_id)
            JOIN eureka_secrets.mcp_tokens t USING (credential_ref)
            WHERE g.tenant_id=%s AND g.installation_id=%s AND g.actor_ref=%s
              AND g.provider=%s AND i.active
        """, (*principal.scope, provider)).fetchone()
    if row is None:
        return None
    ref, expires_at, sealed_access, sealed_refresh = row
    access = cipher.open_mcp_token(principal, ref, sealed_access, kind="access")
    refresh = (cipher.open_mcp_token(principal, ref, sealed_refresh, kind="refresh")
               if sealed_refresh is not None else None)
    return ActiveMcpGrant(principal, ref, access, refresh, expires_at)


def mcp_grant_is_current(conn, principal: Principal, *, provider: str, credential_ref: UUID) -> bool:
    with conn.transaction():
        row = conn.execute("""
            SELECT 1 FROM public.mcp_grants g
            JOIN installations i USING (tenant_id, installation_id)
            JOIN eureka_secrets.mcp_tokens t USING (credential_ref)
            WHERE g.tenant_id=%s AND g.installation_id=%s AND g.actor_ref=%s
              AND g.provider=%s AND g.credential_ref=%s AND i.active AND g.expires_at>clock_timestamp()
        """, (*principal.scope, provider, credential_ref)).fetchone()
    return row is not None


def update_refreshed_mcp_grant(conn, principal: Principal, *, provider: str, expected_ref: UUID,
                               new_expires_at: datetime, sealed_access: bytes,
                               sealed_refresh: bytes | None) -> bool:
    """Persist refreshed tokens only if the exact grant is still active (never resurrects a revoked grant)."""
    with conn.transaction():
        _lock_installation(conn, principal)
        row = conn.execute("""
            UPDATE public.mcp_grants SET expires_at=%s, updated_at=clock_timestamp()
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
              AND provider=%s AND credential_ref=%s
            RETURNING credential_ref
        """, (new_expires_at, *principal.scope, provider, expected_ref)).fetchone()
        if row is None:
            return False
        conn.execute("""
            UPDATE eureka_secrets.mcp_tokens
            SET sealed_access_token=%s, sealed_refresh_token=COALESCE(%s, sealed_refresh_token)
            WHERE credential_ref=%s
        """, (sealed_access, sealed_refresh, expected_ref))
        return True


def discard_expired_mcp_states(conn, tenant: str, installation: str) -> None:
    with conn.transaction():
        conn.execute("""
            DELETE FROM public.mcp_oauth_states
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
