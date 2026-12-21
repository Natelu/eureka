"""Resume an approved goal only after a matching, verified ledger operation."""
from dataclasses import asdict
from hashlib import sha256
import json

from eureka.agent.budget import MAX_UNIFIED_LOOP_STEPS
from eureka.agent.goal_policy import goal_items
from eureka.agent.planner import ModelCallFailed
from eureka.identity.authorization import Principal
from eureka.tasks import memory_clear
from eureka.tasks.inbox import InboundEvent, _receive
from eureka.tasks.leases import _require_owner
from eureka.tasks.pending_question import PendingQuestion

_PREFIX = "goal-resume:"


def needs_continuation(memory, handoff) -> bool:
    """Skip an extra after_write turn when an explicit goal_plan has no remaining objectives after this write."""
    plan = memory.facts.get("goal_plan")
    objectives = memory.facts.get("objectives")
    if not plan or not objectives:
        return True
    evidence = dict(memory.evidence())
    write_step = -(len(memory.facts.get("verified_writes", ())) + 1)
    evidence[str(write_step)] = handoff.kind + "_write"
    items = goal_items(evidence, objectives, memory.facts.get("read_scopes"))
    return any(item["step"] is None for item in items.values())


def snapshot(pending, memory, handoff):
    """Keep private references encrypted. Project only allowlisted action fields to the planner."""
    try:
        payload = json.loads(handoff.payload)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        payload = {"subject" if handoff.kind == "todo" else "summary": handoff.payload}
    canonical = json.dumps([handoff.kind, payload], ensure_ascii=False, sort_keys=True)
    key = sha256(canonical.encode()).hexdigest()
    if key in memory.write_keys or len(memory.write_keys) >= MAX_UNIFIED_LOOP_STEPS:
        raise ModelCallFailed("repeated_write", "goal_review")
    fields = {k: str(payload[k])[:160] for k in (
        "subject", "summary", "original_summary", "due_time", "start", "end",
        "start_date", "end_date", "location", "description", "online_meeting",
    ) if payload.get(k) is not None}
    action = {"kind": handoff.kind + "_write", "action": payload.get("action", "create"), **fields}
    data = asdict(pending)
    del data["expires_at"]
    # Preserve proof of earlier reads, but never reuse a pre-write response for a post-write lookup.
    state = memory.snapshot()
    state.update(read_cache={}, resuming_reads=False)
    data.update(business_tool="agent", loop_state=state)
    result = {"pending": data, "key": key, "action": action}
    if len(json.dumps(result, ensure_ascii=False).encode()) > 18000:
        raise ModelCallFailed("continuation_limit", "goal_review")
    return result


def enqueue_verified(conn, tenant, installation, cipher, question_cipher):
    """Claim one terminal child and enqueue its next turn atomically, including after restarts."""
    with conn.transaction():
        row = conn.execute("""
            SELECT g.goal_id,g.child_task,g.credential_ref,e.actor_ref,e.conversation_ref,
                   t.status,w.status,w.operation_id,w.verified_at
            FROM eureka_secrets.agent_goals g
            JOIN tasks t ON (t.tenant_id,t.installation_id,t.task_id)=(g.tenant_id,g.installation_id,g.child_task)
            JOIN event_inbox e ON (e.tenant_id,e.installation_id,e.event_key)=
                                  (t.tenant_id,t.installation_id,t.event_key)
            JOIN tasks root ON (root.tenant_id,root.installation_id,root.task_id)=
                               (g.tenant_id,g.installation_id,g.goal_id)
            JOIN event_inbox origin ON (origin.tenant_id,origin.installation_id,origin.event_key)=
                                      (root.tenant_id,root.installation_id,root.event_key)
            LEFT JOIN write_operations w ON (w.tenant_id,w.installation_id,w.task_id,w.credential_ref,
                                            w.actor_ref,w.conversation_ref)=
                            (g.tenant_id,g.installation_id,g.child_task,g.credential_ref,e.actor_ref,e.conversation_ref)
            WHERE (g.tenant_id,g.installation_id)=(%s,%s) AND g.state='PROPOSAL_QUEUED'
              AND g.continuation IS NOT NULL AND g.expires_at>clock_timestamp()
              AND e.conversation_kind='private' AND origin.conversation_kind='private'
              AND (origin.actor_ref,origin.conversation_ref)=(e.actor_ref,e.conversation_ref)
              AND t.status IN ('SUCCEEDED','CANCELLED','EXPIRED','FAILED','UNKNOWN')
            ORDER BY g.expires_at,g.goal_id LIMIT 1 FOR UPDATE OF g SKIP LOCKED
        """, (tenant, installation)).fetchone()
        if not row:
            return None
        goal, child, grant, actor, chat, status, operation, operation_id, verified_at = row
        principal = Principal(tenant, installation, actor)
        if (status != "SUCCEEDED" or operation != "VERIFIED" or not verified_at
                or not cipher.credential_is_current(conn, principal, grant)):
            conn.execute("""
                UPDATE eureka_secrets.agent_goals SET state=%s,continuation=NULL
                WHERE (tenant_id,installation_id,goal_id)=(%s,%s,%s)
            """, ("CANCELLED" if status == "CANCELLED" else "BLOCKED", tenant, installation, goal))
            return None
        if not memory_clear.context_task_current(conn, (*principal.scope, chat), goal):
            # Only abandon the unused automatic continuation; retain the verified write and result.
            conn.execute("""
                UPDATE eureka_secrets.agent_goals SET state='BLOCKED',continuation=NULL
                WHERE (tenant_id,installation_id,goal_id)=(%s,%s,%s)
            """, (tenant, installation, goal))
            return None
        event = InboundEvent(tenant, installation, _PREFIX + str(operation_id), actor, chat,
                             "private", "model_query")
        # An internal turn must not refresh personal activity or be interpreted as a user's reply.
        task = _receive(conn, event, question="verified_write", cipher=question_cipher, user_action=False)
        conn.execute("""
            UPDATE eureka_secrets.agent_goals SET current_task=%s,state='ACTIVE'
            WHERE (tenant_id,installation_id,goal_id,child_task)=(%s,%s,%s,%s)
        """, (task, tenant, installation, goal, child))
        return task


def load_verified(conn, lease, execution, cipher):
    """Never reinterpret an expired or revoked internal turn as a new user request."""
    if execution.question != "verified_write":
        return None
    with conn.transaction():
        actor, chat, kind, command = _require_owner(conn, lease)
        event_key, = conn.execute("""
            SELECT event_key FROM tasks WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, lease.key).fetchone()
        if not event_key.startswith(_PREFIX):
            return None
        principal = execution.principal
        if (principal.scope != (*lease.key[:2], actor) or (kind, command) != ("private", "model_query")
                or not cipher.credential_is_current(conn, principal, execution.credential_ref)):
            raise PermissionError("continuation delegation unavailable")
        row = conn.execute("""
            SELECT g.goal_id,g.ciphertext,g.child_task,g.continuation,g.expires_at
            FROM eureka_secrets.agent_goals g JOIN write_operations w
              ON (w.tenant_id,w.installation_id,w.task_id,w.credential_ref)=
                 (g.tenant_id,g.installation_id,g.child_task,g.credential_ref)
            WHERE (g.tenant_id,g.installation_id,g.current_task,g.credential_ref)=(%s,%s,%s,%s)
              AND g.state='ACTIVE' AND g.expires_at>clock_timestamp() AND g.continuation IS NOT NULL
              AND w.actor_ref=%s AND w.conversation_ref=%s AND w.operation_id::text=%s
              AND w.status='VERIFIED' AND w.verified_at IS NOT NULL
        """, (*lease.key, execution.credential_ref, actor, chat, event_key.removeprefix(_PREFIX))).fetchone()
        if not row:
            raise PermissionError("continuation evidence unavailable")
        goal_id, original, child, sealed, expires_at = row
        if not memory_clear.context_task_current(conn, (*principal.scope, chat), goal_id):
            raise PermissionError("continuation was reset")
    data = json.loads(cipher.open_goal_continuation(principal, child, sealed))
    pending = data["pending"]
    if cipher.open_goal(principal, goal_id, original) != pending["goal"]:
        raise PermissionError("continuation goal mismatch")
    state = pending["loop_state"]
    state["write_keys"].append(data["key"])
    writes = state["facts"].setdefault("verified_writes", [])
    writes.append({**data["action"], "step": -len(writes) - 1})
    pending.update(goal_id=str(goal_id), call_id=str(lease.task_id), history=tuple(pending["history"]))
    return PendingQuestion(**pending, expires_at=expires_at)
