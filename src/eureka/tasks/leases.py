"""PostgreSQL job ownership and fencing for task workers."""
from dataclasses import dataclass
import json
from uuid import UUID, uuid4

from psycopg.pq import TransactionStatus

from eureka.identity.admission import actor_list
from eureka.ops.collector import task_event


@dataclass(frozen=True)
class LeasedJob:
    tenant: str
    installation: str
    task_id: UUID
    token: UUID
    actor: str
    conversation: str
    kind: str
    bot_user_ref: str | None = None
    trace_id: UUID | None = None
    reclaimed: bool = False

    @property
    def key(self):
        return self.tenant, self.installation, self.task_id


def _lock_active_installation(conn, tenant, installation):
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise ValueError("job mutation requires an explicit transaction")
    return conn.execute("""
        SELECT 1 FROM installations WHERE tenant_id=%s AND installation_id=%s AND active FOR SHARE
    """, (tenant, installation)).fetchone() is not None


def _check_duration(seconds):
    if type(seconds) is not int or not 1 <= seconds <= 300:
        raise ValueError("lease duration outside supported range")


_ACTIVE_MODEL_QUERY = """
    SELECT 1 FROM jobs active_job
    JOIN tasks active_task USING (tenant_id, installation_id, task_id)
    JOIN event_inbox active_event USING (tenant_id, installation_id, event_key)
    WHERE active_job.tenant_id={tenant} AND active_job.installation_id={installation}
      AND active_event.actor_ref={actor} AND active_event.command='model_query'
      AND active_task.status='RUNNING' AND active_job.lease_until>clock_timestamp()
"""


def claim(conn, tenant, installation, *, command, seconds=30, actor=None):
    """Lease one queued or expired job within the caller's transaction."""
    _check_duration(seconds)
    if not _lock_active_installation(conn, tenant, installation):
        return None
    quota = command == "model_query"
    busy = _ACTIVE_MODEL_QUERY.format(tenant="j.tenant_id", installation="j.installation_id", actor="e.actor_ref")
    admitted = actor_list(actor)
    skipped = []
    while True:
        row = conn.execute(f"""
            SELECT j.task_id, e.actor_ref, e.conversation_ref, e.conversation_kind, e.bot_user_ref, t.trace_id,
                   t.status='RUNNING'
            FROM jobs j
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            WHERE j.tenant_id=%s AND j.installation_id=%s AND e.command=%s
              AND (%s::text[] IS NULL OR e.actor_ref=ANY(%s::text[]))
              AND e.actor_ref <> ALL(%s::text[])
              AND e.conversation_kind IN ('private', 'group') AND j.available_at<=clock_timestamp()
              AND (t.status='QUEUED' AND j.lease_token IS NULL
                   OR t.status='RUNNING' AND j.lease_until<=clock_timestamp())
              AND (NOT %s OR (NOT EXISTS ({busy}) AND NOT EXISTS (
                  SELECT 1 FROM event_inbox prior
                  JOIN tasks pt USING (tenant_id, installation_id, event_key)
                  JOIN jobs pj USING (tenant_id, installation_id, task_id)
                  WHERE (prior.tenant_id,prior.installation_id,prior.actor_ref,prior.conversation_ref)
                      = (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)
                    AND prior.command='model_query' AND prior.conversation_kind='private'
                    AND (prior.received_at,pt.task_id)<(e.received_at,t.task_id)
                    AND pt.status IN ('QUEUED','RUNNING','PAUSED')
              )))
            ORDER BY j.available_at, j.task_id LIMIT 1 FOR UPDATE OF j, t SKIP LOCKED
        """, (tenant, installation, command, admitted, admitted, skipped, quota)).fetchone()
        if row is None:
            return None
        task_id, actor, conversation, kind, bot_user_ref, trace_id, reclaimed = row
        if not quota or _try_model_query_admission(conn, tenant, installation, actor):
            break
        skipped.append(actor)
    lease = LeasedJob(tenant, installation, task_id, uuid4(), actor, conversation, kind, bot_user_ref, trace_id, reclaimed)
    conn.execute("""
        UPDATE jobs SET lease_token=%s, lease_until=clock_timestamp()+%s*interval '1 second'
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, (lease.token, seconds, *lease.key))
    conn.execute("""
        UPDATE tasks SET status='RUNNING' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
    return lease


# Shared by the outbox claim and direct AI-card routing. Bind e and t to
# the current event and task. Unknown delivery is terminal, never retried here.
EARLIER_PRIVATE_REPLY = """
    EXISTS (
        SELECT 1 FROM event_inbox prior
        JOIN tasks pt USING (tenant_id, installation_id, event_key)
        JOIN reply_outbox pending USING (tenant_id, installation_id, task_id)
        WHERE (prior.tenant_id,prior.installation_id,prior.actor_ref,prior.conversation_ref)
            = (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)
          AND prior.command='model_query' AND prior.conversation_kind='private'
          AND (prior.received_at,pt.task_id)<(e.received_at,t.task_id)
          AND pending.delivery_status IN ('PENDING','SENDING')
    )
"""


def has_earlier_reply(conn, lease):
    return conn.execute(f"""
        SELECT {EARLIER_PRIVATE_REPLY}
        FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
        WHERE (t.tenant_id,t.installation_id,t.task_id)=(%s,%s,%s)
    """, lease.key).fetchone()[0]


def _try_model_query_admission(conn, tenant, installation, actor):
    # Serialize admission for this employee without holding the lock during external calls.
    key = json.dumps(["eureka-model-query-quota", tenant, installation, actor])
    locked, = conn.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (key,),
    ).fetchone()
    if not locked:
        return False
    # A second statement sees a competing worker's commit under READ COMMITTED.
    active = _ACTIVE_MODEL_QUERY.format(tenant="%s", installation="%s", actor="%s")
    return conn.execute(active, (tenant, installation, actor)).fetchone() is None


def renew(conn, lease, *, seconds=30):
    _check_duration(seconds)
    _require_owner(conn, lease)
    conn.execute("""
        UPDATE jobs SET lease_until=clock_timestamp()+%s*interval '1 second'
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, (seconds, *lease.key))


def requeue_after(conn, lease, *, seconds):
    _check_duration(seconds)
    _require_owner(conn, lease)
    conn.execute("""
        UPDATE tasks SET status='QUEUED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
    conn.execute("""
        UPDATE jobs SET lease_token=NULL, lease_until=NULL,
            available_at=clock_timestamp()+%s*interval '1 second'
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, (seconds, *lease.key))


def remaining_agent_seconds(conn, lease):
    """Return remaining time under both the current lease and the request retention."""
    row = conn.execute("""
        SELECT EXTRACT(EPOCH FROM LEAST(j.lease_until,q.expires_at) - clock_timestamp())
        FROM jobs j JOIN eureka_secrets.model_questions q USING (tenant_id, installation_id, task_id)
        WHERE (j.tenant_id,j.installation_id,j.task_id)=(%s,%s,%s) AND j.lease_token=%s
    """, (*lease.key, lease.token)).fetchone()
    return max(0.0, float(row[0])) if row is not None and row[0] is not None else 0.0


def finish_with_reply(conn, lease, *, template, status="SUCCEEDED"):
    """Finish owned work and queue its reply in the caller's transaction."""
    if status not in ("SUCCEEDED", "FAILED", "UNKNOWN"):
        raise ValueError("invalid terminal status")
    actor, conversation, kind, command = _require_owner(conn, lease)
    destination = actor if kind == "private" else conversation
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref,
                                  conversation_kind, template)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (*lease.key, destination, kind, template))
    conn.execute("""
        UPDATE tasks SET status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, (status, *lease.key))
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    if command == "model_query":
        task_event(lease, "ops_task_result", status)


def _require_owner(conn, lease):
    if _lock_active_installation(conn, lease.tenant, lease.installation):
        current = conn.execute("""
            SELECT e.actor_ref, e.conversation_ref, e.conversation_kind, e.command
            FROM jobs j JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            WHERE j.tenant_id=%s AND j.installation_id=%s AND j.task_id=%s
              AND j.lease_token=%s AND j.lease_until>clock_timestamp() AND t.status='RUNNING'
            FOR UPDATE OF j, t
        """, (*lease.key, lease.token)).fetchone()
        if current:
            return current
    raise PermissionError("job lease expired or superseded")


def profile_subject(conn, lease):
    actor, _, kind, command = _require_owner(conn, lease)
    if kind != "private" or command not in ("self_profile", "model_query"):
        raise PermissionError("self-profile requires its original private task")
    return actor


def discard_model_question(conn, lease):
    """Remove the encrypted prompt in the same transaction as model task completion."""
    conn.execute("""
        DELETE FROM eureka_secrets.model_questions
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
