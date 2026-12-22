"""Persist and fence a single external write without performing the provider call."""
import hashlib
import json
import logging
import secrets
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from psycopg.pq import TransactionStatus

from eureka.agent.telemetry import log_fields, task_log_context
from eureka.identity.authorization import Principal, record_personal_activity
from eureka.tasks.leases import _lock_active_installation, _require_owner

logger = logging.getLogger(__name__)


def _log_write_transition(operation_id, status, **task_fields):
    logger.info("write_transition_staged", extra=log_fields(
        "write_transition_staged", operation_id=str(operation_id), state=status, **task_fields,
    ))


def _log_leased_transition(lease, operation_id, status):
    with task_log_context(lease):
        _log_write_transition(operation_id, status)


@dataclass(frozen=True)
class WritePlan:
    tool: str
    provider: str
    resource: str
    arguments: dict = field(repr=False)

    def canonical(self):
        return json.dumps(
            [self.tool, self.provider, self.resource, self.arguments],
            sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        )

    def digest(self):
        return hashlib.sha256(self.canonical().encode()).digest()


@dataclass(frozen=True)
class WriteConfirmation:
    operation_id: UUID
    nonce: str = field(repr=False)


def _grant_current(conn, principal, credential_ref):
    return conn.execute("""
        SELECT 1 FROM personal_grants JOIN eureka_secrets.delegated_tokens USING (credential_ref)
        WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND credential_ref=%s
          AND expires_at>clock_timestamp() AND idle_expires_at>clock_timestamp()
    """, (*principal.scope, credential_ref)).fetchone() is not None


def offer_write(conn, lease, plan, credential_ref, cipher):
    """Within the owned task transaction, bind the proposal to the original private conversation."""
    actor, conversation, kind, _ = _require_owner(conn, lease)
    principal = Principal(lease.tenant, lease.installation, actor)
    if kind != "private" or not _grant_current(conn, principal, credential_ref):
        raise PermissionError("write requires the original private task and current grant")
    offer = WriteConfirmation(uuid4(), secrets.token_urlsafe(32))
    canonical = plan.canonical()
    conn.execute("""
        INSERT INTO write_operations (tenant_id, installation_id, task_id, operation_id, actor_ref,
            conversation_ref, credential_ref, plan_hash, confirmation_hash, expires_at, status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '5 minutes','WAITING')
    """, (*lease.key, offer.operation_id, actor, conversation, credential_ref,
          hashlib.sha256(canonical.encode()).digest(), hashlib.sha256(offer.nonce.encode()).digest()))
    conn.execute("INSERT INTO eureka_secrets.write_plans (operation_id, ciphertext) VALUES (%s,%s)",
                 (offer.operation_id, cipher.seal_write_plan(principal, offer.operation_id, canonical)))
    conn.execute("""
        UPDATE tasks SET status='WAITING_CONFIRMATION' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    _log_leased_transition(lease, offer.operation_id, "WAITING")
    return offer


def load_write_plan(conn, lease, cipher):
    """Recover the approved plan with an active, matching worker lease and credential."""
    actor, conversation, kind, _ = _require_owner(conn, lease)
    if kind != "private":
        return None
    row = conn.execute("""
        SELECT operation_id, credential_ref, plan_hash, status, dispatch_lease
        FROM write_operations WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
          AND actor_ref=%s AND conversation_ref=%s FOR UPDATE
    """, (*lease.key, actor, conversation)).fetchone()
    if row is None:
        return None
    operation_id, credential_ref, digest, status, dispatch_lease = row
    if status == "DISPATCHED" and dispatch_lease != lease.token:
        conn.execute("UPDATE write_operations SET status='UNKNOWN' WHERE operation_id=%s", (operation_id,))
        _log_leased_transition(lease, operation_id, "UNKNOWN")
    principal = Principal(lease.tenant, lease.installation, actor)
    if status not in ("CONFIRMED", "VERIFYING") or not _grant_current(conn, principal, credential_ref):
        return None
    stored = conn.execute("""
        SELECT p.ciphertext FROM eureka_secrets.write_plans p JOIN write_operations w USING (operation_id)
        WHERE operation_id=%s AND p.expires_at>clock_timestamp()
          AND (w.status='VERIFYING' OR w.expires_at>clock_timestamp())
    """, (operation_id,)).fetchone()
    if stored is None:
        return None
    plaintext = cipher.open_write_plan(principal, operation_id, stored[0])
    if hashlib.sha256(plaintext.encode()).digest() != digest:
        raise PermissionError("write plan does not match confirmation")
    return operation_id, WritePlan(*json.loads(plaintext))


def discard_expired_write_plans(conn, tenant, installation):
    """Close overdue unconfirmed tasks and purge write plans beyond their retention."""
    with conn.transaction():
        conn.execute("""
            WITH expired AS (
                SELECT w.tenant_id, w.installation_id, w.task_id, w.operation_id
                FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
                WHERE w.tenant_id=%s AND w.installation_id=%s
                  AND w.status='WAITING' AND t.status='WAITING_CONFIRMATION'
                  AND w.expires_at<=clock_timestamp()
                ORDER BY w.expires_at, w.operation_id
                LIMIT 100 FOR UPDATE OF w, t SKIP LOCKED
            ), closed AS (
                UPDATE write_operations w SET status='EXPIRED' FROM expired e
                WHERE w.operation_id=e.operation_id
                RETURNING w.tenant_id, w.installation_id, w.task_id, w.operation_id
            ), finished AS (
                UPDATE tasks t SET status='EXPIRED' FROM closed c
                WHERE (t.tenant_id,t.installation_id,t.task_id)=(c.tenant_id,c.installation_id,c.task_id)
                RETURNING c.operation_id
            )
            DELETE FROM eureka_secrets.write_plans p USING finished f
            WHERE p.operation_id=f.operation_id
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.write_plans p USING write_operations w
            WHERE p.operation_id=w.operation_id AND w.tenant_id=%s AND w.installation_id=%s
              AND p.expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.confirmation_cards c USING write_operations w
            WHERE c.operation_id=w.operation_id AND w.tenant_id=%s AND w.installation_id=%s
              AND c.expires_at<=clock_timestamp()
        """, (tenant, installation))


def confirm_write_digest(conn, principal, conversation, plan_digest: bytes, offer: WriteConfirmation):
    """Consume a matching confirmation by plan digest and queue the original task in one transaction."""
    if not isinstance(offer.nonce, str) or len(offer.nonce) != 43:
        return False
    if not isinstance(plan_digest, (bytes, bytearray, memoryview)) or len(plan_digest) != 32:
        return False
    if not _lock_active_installation(conn, *principal.scope[:2]):
        return False
    row = conn.execute("""
        SELECT w.task_id, w.credential_ref, t.trace_id FROM write_operations w
        JOIN tasks t USING (tenant_id, installation_id, task_id)
        WHERE w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s
          AND w.operation_id=%s AND w.conversation_ref=%s AND w.plan_hash=%s
          AND w.confirmation_hash=%s AND w.status='WAITING' AND t.status='WAITING_CONFIRMATION'
          AND w.expires_at>clock_timestamp() FOR UPDATE OF w, t
    """, (*principal.scope, offer.operation_id, conversation, bytes(plan_digest),
          hashlib.sha256(offer.nonce.encode()).digest())).fetchone()
    if row is None or not _grant_current(conn, principal, row[1]):
        return False
    key = (*principal.scope[:2], row[0])
    marked = conn.execute("""
        UPDATE write_operations SET status='CONFIRMED'
        WHERE operation_id=%s AND expires_at>clock_timestamp() RETURNING operation_id
    """, (offer.operation_id,)).fetchone()
    if marked is None:
        return False
    record_personal_activity(conn, principal, credential_ref=row[1])
    conn.execute("UPDATE tasks SET status='QUEUED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", key)
    conn.execute("INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)", key)
    conn.execute("DELETE FROM eureka_secrets.calendar_confirmation_messages WHERE operation_id=%s",
                 (offer.operation_id,))
    _log_write_transition(offer.operation_id, "CONFIRMED", task_id=row[0], trace_id=row[2])
    return True


def confirm_write(conn, principal, conversation, plan, offer):
    """Consume a matching confirmation and queue the original task in one transaction."""
    return confirm_write_digest(conn, principal, conversation, plan.digest(), offer)


def cancel_write(conn, principal, conversation, offer: WriteConfirmation):
    """Cancel a pending confirmation and purge its stored write plan in one transaction."""
    if not isinstance(offer.nonce, str) or len(offer.nonce) != 43:
        return False
    if not _lock_active_installation(conn, *principal.scope[:2]):
        return False
    row = conn.execute("""
        SELECT w.task_id, t.trace_id FROM write_operations w
        JOIN tasks t USING (tenant_id, installation_id, task_id)
        WHERE w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s
          AND w.operation_id=%s AND w.conversation_ref=%s
          AND w.confirmation_hash=%s AND w.status='WAITING' AND t.status='WAITING_CONFIRMATION'
          AND w.expires_at>clock_timestamp() FOR UPDATE OF w, t
    """, (*principal.scope, offer.operation_id, conversation,
          hashlib.sha256(offer.nonce.encode()).digest())).fetchone()
    if row is None:
        return False
    key = (*principal.scope[:2], row[0])
    marked = conn.execute("""
        UPDATE write_operations SET status='CANCELLED'
        WHERE operation_id=%s AND status='WAITING' RETURNING operation_id
    """, (offer.operation_id,)).fetchone()
    if marked is None:
        return False
    conn.execute("UPDATE tasks SET status='CANCELLED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", key)
    conn.execute("DELETE FROM eureka_secrets.write_plans WHERE operation_id=%s", (offer.operation_id,))
    conn.execute("DELETE FROM eureka_secrets.calendar_confirmation_messages WHERE operation_id=%s",
                 (offer.operation_id,))
    _log_write_transition(offer.operation_id, "CANCELLED", task_id=row[0], trace_id=row[1])
    return True


def reserve_write(conn, lease, plan):
    """Return a dispatch reservation only after it commits in its own transaction."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("dispatch reservation requires a standalone transaction")
    with conn.transaction():
        actor, conversation, kind, _ = _require_owner(conn, lease)
        if kind != "private":
            return None
        row = conn.execute("""
            SELECT operation_id, credential_ref, status, dispatch_lease FROM write_operations
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND actor_ref=%s
              AND conversation_ref=%s AND plan_hash=%s FOR UPDATE
        """, (*lease.key, actor, conversation, plan.digest())).fetchone()
        if row is None:
            return None
        operation_id, credential_ref, status, dispatch_lease = row
        if status == "DISPATCHED" and dispatch_lease != lease.token:
            conn.execute("UPDATE write_operations SET status='UNKNOWN' WHERE operation_id=%s", (operation_id,))
            _log_leased_transition(lease, operation_id, "UNKNOWN")
        if status != "CONFIRMED" or not _grant_current(conn, Principal(lease.tenant, lease.installation, actor),
                                                        credential_ref):
            return None
        reserved = conn.execute("""
            UPDATE write_operations SET status='DISPATCHED', dispatch_lease=%s
            WHERE operation_id=%s AND expires_at>clock_timestamp() RETURNING operation_id
        """, (lease.token, operation_id)).fetchone()
        if reserved:
            _log_leased_transition(lease, operation_id, "DISPATCHED")
        return reserved[0] if reserved else None


def record_write_receipt(conn, lease, operation_id, receipt):
    """Record provider acceptance or an indeterminate response under the dispatch lease."""
    if receipt is not None and (
        not isinstance(receipt, str) or not receipt.strip() or len(receipt) > 512
    ):
        raise ValueError("invalid provider receipt")
    actor, conversation, kind, _ = _require_owner(conn, lease)
    if kind != "private":
        return False
    status = "UNKNOWN" if receipt is None else "VERIFYING"
    recorded = conn.execute("""
        UPDATE write_operations SET status=%s, receipt=%s
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND operation_id=%s
          AND actor_ref=%s AND conversation_ref=%s AND dispatch_lease=%s AND status='DISPATCHED'
        RETURNING operation_id
    """, (status, receipt, *lease.key, operation_id,
          actor, conversation, lease.token)).fetchone() is not None
    if recorded:
        _log_leased_transition(lease, operation_id, status)
    return recorded


@dataclass(frozen=True)
class WriteReadback:
    """Restricted to the verified adapter's normalized provider response."""

    resource_id: str = field(repr=False)
    observed_plan: WritePlan = field(repr=False)


def write_receipt_for_readback(conn, lease, plan, operation_id):
    """Return the receipt only to the current authorized readback worker."""
    actor, conversation, kind, _ = _require_owner(conn, lease)
    if kind != "private":
        return None
    row = conn.execute("""
        SELECT credential_ref, receipt FROM write_operations
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND operation_id=%s
          AND actor_ref=%s AND conversation_ref=%s AND plan_hash=%s AND status='VERIFYING'
        FOR UPDATE
    """, (*lease.key, operation_id, actor, conversation, plan.digest())).fetchone()
    if row is None or not _grant_current(conn, Principal(lease.tenant, lease.installation, actor), row[0]):
        return None
    return row[1]


def record_write_readback(conn, lease, plan, operation_id, evidence: WriteReadback):
    """A successful HTTP submission alone cannot mark an operation verified."""
    receipt = write_receipt_for_readback(conn, lease, plan, operation_id)
    if receipt is None or receipt != evidence.resource_id or plan.digest() != evidence.observed_plan.digest():
        return False
    conn.execute("""
        UPDATE write_operations SET status='VERIFIED', verified_at=clock_timestamp()
        WHERE operation_id=%s
    """, (operation_id,))
    conn.execute("DELETE FROM eureka_secrets.write_plans WHERE operation_id=%s", (operation_id,))
    _log_leased_transition(lease, operation_id, "VERIFIED")
    return True
