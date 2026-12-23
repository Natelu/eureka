"""Private goal lifecycle. Only a claimed continuation may advance an existing goal."""
from contextlib import contextmanager
from uuid import UUID

from eureka.tasks.leases import _require_owner


def register_plan(memory, proposal):
    """Bind the first admitted ordered plan to this goal's encrypted continuation state."""
    if proposal.goal_plan and not memory.facts.get("objectives"):
        memory.facts["objectives"] = list(proposal.objectives)
        memory.facts["goal_plan"] = {f"O{i}": item for i, item in enumerate(proposal.goal_plan, 1)}


def start_goal(conn, lease, execution, cipher, question, expires_at):
    with conn.transaction():
        actor, _, kind, command = _require_owner(conn, lease)
        if (execution.principal.scope != (*lease.key[:2], actor)
                or (kind, command) != ("private", "model_query")
                or not cipher.credential_is_current(conn, execution.principal, execution.credential_ref)):
            raise PermissionError("private goal requires active delegation")
        _bind(conn, lease, execution, cipher, lease.task_id, question, expires_at)


def resume_goal(conn, lease, execution, cipher, pending):
    """Called inside claim_pending, under the same lease and row lock."""
    source = UUID(pending.call_id)
    if not pending.goal_id:
        # A pre-migration question has no durable identity before its last prompt.
        _bind(conn, lease, execution, cipher, source, pending.goal, pending.expires_at)
        return
    goal_id = UUID(pending.goal_id)
    row = conn.execute("""
        UPDATE eureka_secrets.agent_goals SET current_task=%s, state='ACTIVE'
        WHERE (tenant_id,installation_id,goal_id,credential_ref)=(%s,%s,%s,%s)
          AND expires_at>%s AND (
            (current_task=%s AND state IN ('WAITING_INPUT','INTERRUPTED'))
            OR (current_task=%s AND state='ACTIVE')
          )
        RETURNING ciphertext
    """, (lease.task_id, *lease.key[:2], goal_id, execution.credential_ref,
          execution.received_at, source, lease.task_id)).fetchone()
    if not row or cipher.open_goal(execution.principal, goal_id, row[0]) != pending.goal:
        raise PermissionError("goal continuation mismatch")


def _bind(conn, lease, execution, cipher, goal_id, question, expires_at):
    sealed = cipher.seal_goal(execution.principal, goal_id, question)
    row = conn.execute("""
        INSERT INTO eureka_secrets.agent_goals AS g
            (tenant_id,installation_id,goal_id,current_task,credential_ref,ciphertext,expires_at,state)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'ACTIVE')
        ON CONFLICT (tenant_id,installation_id,goal_id) DO UPDATE SET current_task=excluded.current_task
        WHERE g.current_task=excluded.current_task AND g.credential_ref=excluded.credential_ref
          AND g.state='ACTIVE'
        RETURNING ciphertext
    """, (*lease.key[:2], goal_id, lease.task_id, execution.credential_ref, sealed, expires_at)).fetchone()
    if not row or cipher.open_goal(execution.principal, goal_id, row[0]) != question:
        raise PermissionError("goal replay mismatch")


def record_review(conn, lease, step):
    """The model step is encrypted and bound to the exact observation snapshot on replay."""
    with conn.transaction():
        _require_owner(conn, lease)
        row = conn.execute("""
            UPDATE eureka_secrets.agent_goals g SET review_step=%s
            WHERE (tenant_id,installation_id,current_task)=(%s,%s,%s) AND state='ACTIVE'
              AND expires_at>clock_timestamp() AND EXISTS (
                SELECT 1 FROM eureka_secrets.agent_model_steps s
                WHERE (s.tenant_id,s.installation_id,s.task_id)=(g.tenant_id,g.installation_id,g.current_task)
                  AND s.step_no=%s AND s.result_ciphertext IS NOT NULL
              )
            RETURNING goal_id
        """, (step, *lease.key, step)).fetchone()
        if not row:
            raise PermissionError("goal review unavailable")


def publish_result(conn, lease):
    conn.execute("""
        UPDATE eureka_secrets.agent_goals g
        SET continuation=NULL, state=CASE WHEN t.status<>'SUCCEEDED' OR g.expires_at<=clock_timestamp() THEN 'BLOCKED'
                       WHEN g.review_step IS NOT NULL THEN 'COMPLETED' ELSE 'REVIEW_REQUIRED' END
        FROM tasks t WHERE (t.tenant_id,t.installation_id,t.task_id)=(%s,%s,%s)
          AND (g.tenant_id,g.installation_id,g.current_task)=(t.tenant_id,t.installation_id,t.task_id)
          AND g.state='ACTIVE'
    """, lease.key)


def transition(conn, lease, state, *, child=None, continuation=None):
    """Only the active turn can publish a boundary, in its existing result transaction."""
    row = conn.execute("""
        UPDATE eureka_secrets.agent_goals SET state=%s, child_task=%s, review_step=NULL, continuation=%s
        WHERE (tenant_id,installation_id,current_task)=(%s,%s,%s) AND state='ACTIVE'
        RETURNING goal_id
    """, (state, child, continuation, *lease.key)).fetchone()
    return str(row[0]) if row else None


@contextmanager
def finish_turn(conn, lease, command):
    """Specific boundaries take precedence. A successful turn still needs goal review."""
    with conn.transaction():
        yield
        if command == "model_query":
            publish_result(conn, lease)
