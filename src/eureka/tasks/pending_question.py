"""Persist a bounded private question/answer continuation under its original delegation."""
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
import json
import logging
from zoneinfo import ZoneInfo

from eureka.agent.telemetry import log_fields
from eureka.tasks.calendar_read_reply import TEMPLATE, PRIVATE_NOTICE
from eureka.tasks import goal_controller
from eureka.tasks.leases import _require_owner
from eureka.tasks import memory_clear
from eureka.tools.ask_user_question import ASK, UserQuestions

logger = logging.getLogger(__name__)
_PREFIX = "eureka-pending-question-v1\n"
_INTERRUPTED_PREFIX = "eureka-interrupted-task-v1\n"
_ZONE = ZoneInfo("Asia/Shanghai")
PENDING_QUESTION_TTL = timedelta(minutes=30)


def _time(value):
    return value.astimezone(_ZONE).isoformat(timespec="seconds")


@dataclass(frozen=True, repr=False)
class PendingQuestion:
    business_tool: str
    goal: str
    requested_at: str
    expires_at: datetime
    call_id: str
    asked: UserQuestions | None
    history: tuple = ()
    loop_state: dict | None = None
    source_group: str | None = None
    quote: str | None = None
    quoted_at: str | None = None
    task_choices: dict | None = None
    interruption: dict | None = None
    goal_id: str | None = None
    participant_change: dict | None = None  # Only serialized into the encrypted private continuation.

    @classmethod
    def start(cls, goal, received, task, asked, quote=None, *, business_tool):
        return cls(business_tool, goal, _time(quote.requested_at if quote else received),
                   received + PENDING_QUESTION_TTL,
                   str(task), asked, source_group=quote.source_group if quote else None,
                   quote=quote.text if quote else None,
                   quoted_at=_time(quote.quoted_at) if quote and quote.quoted_at else None)

    def answer(self, reply, now):
        if self.interruption:
            return {"kind": "resume_interrupted", "answer": reply, "answered_at": _time(now),
                    "interruption": self.interruption}
        return {"kind": "answer_to_pending_question", "tool": ASK, "call_id": self.call_id,
                **asdict(self.asked), "answer": reply, "selected": self.asked.selection(reply), "answered_at": _time(now)}

    def context(self, reply, now):
        return {"request": self.goal, "requested_at": self.requested_at,
                "quoted_message": self.quote, "quoted_at": self.quoted_at,
                "history": self.history, "current": self.answer(reply, now)}

    def advance(self, reply, now, task, asked):
        history = self.history
        if not self.interruption or reply.strip() != "继续":
            history = (*history, self.answer(reply, now))
        return replace(self, call_id=str(task), asked=asked, history=history, interruption=None)

    def encode(self):
        data = asdict(self)
        del data["expires_at"]
        if not self.goal_id:
            del data["goal_id"]
        if not self.interruption:
            del data["interruption"]
        if not self.participant_change:
            del data["participant_change"]
        prefix = _INTERRUPTED_PREFIX if self.interruption else _PREFIX
        return prefix + json.dumps(data, ensure_ascii=False, sort_keys=True)

    @property
    def evidence_key(self):
        return sha256(self.encode().encode()).hexdigest()


def store_pending_question(conn, lease, principal, credential_ref, cipher, pending):
    actor, _, kind, command = _require_owner(conn, lease)
    if actor != principal.actor or kind != "private" or command != "model_query":
        raise PermissionError("pending question requires the original private requester")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    if not pending.task_choices:
        state = "INTERRUPTED" if pending.interruption else "WAITING_INPUT"
        goal_id = goal_controller.transition(conn, lease, state)
        pending = replace(pending, goal_id=goal_id)
    payload = pending.encode()
    sealed = cipher.seal_meeting_clarification(principal, lease.task_id, payload)
    conn.execute("""
        INSERT INTO eureka_secrets.meeting_clarifications
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, expires_at)
        SELECT %s,%s,%s,%s,%s,%s WHERE %s > clock_timestamp()
    """, (*lease.key, credential_ref, sealed, pending.expires_at, pending.expires_at))


MAX_SUSPENDED = 3


def load_pending(conn, lease, execution, cipher, *, source_task=None):
    """Return recent delivered prompts, newest first. A picker is valid for one immediate reply."""
    principal = execution.principal
    with conn.transaction():
        actor, chat, kind, command = _require_owner(conn, lease)
        if principal.scope != (*lease.key[:2], actor) or (kind, command) != ("private", "model_query"):
            raise PermissionError("private owner required")
        if not cipher.credential_is_current(conn, principal, execution.credential_ref):
            return (), None
        rows = conn.execute(f"""
            WITH recent AS (
                SELECT t.tenant_id,t.installation_id,t.task_id,
                       row_number() OVER (ORDER BY e.received_at DESC,t.task_id DESC) AS seq
                FROM event_inbox e JOIN tasks t USING (tenant_id,installation_id,event_key)
                WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
                  AND e.command='model_query' AND e.conversation_kind='private'
                  AND e.received_at<%s AND e.received_at >= %s
                  AND {memory_clear.after_latest_clear("e")}
            )
            SELECT c.task_id,c.ciphertext,c.expires_at,r.seq,g.goal_id,g.ciphertext
            FROM recent r JOIN eureka_secrets.meeting_clarifications c USING (tenant_id,installation_id,task_id)
            JOIN reply_outbox o USING (tenant_id,installation_id,task_id)
            LEFT JOIN eureka_secrets.agent_goals g
              ON (g.tenant_id,g.installation_id,g.credential_ref)=
                 (c.tenant_id,c.installation_id,c.credential_ref)
             AND g.current_task IN (c.task_id,c.resumed_by)
             AND g.expires_at=c.expires_at AND g.state IN ('WAITING_INPUT','INTERRUPTED','ACTIVE')
            WHERE c.credential_ref=%s AND c.expires_at>%s
              AND (c.resumed_by IS NULL OR c.resumed_by=%s)
              AND (%s::uuid IS NULL OR c.task_id=%s OR c.resumed_by IS NULL)
              AND o.template IN (%s,%s) AND o.destination_ref=%s AND o.conversation_kind='private'
              AND o.delivery_status IN ('ACCEPTED','DELIVERED') AND o.accepted_at<%s
            ORDER BY r.seq LIMIT 20
        """, (*principal.scope, chat, execution.received_at, execution.received_at - PENDING_QUESTION_TTL,
              execution.credential_ref,
              execution.received_at, lease.task_id, source_task, source_task, TEMPLATE, PRIVATE_NOTICE, actor, execution.received_at)).fetchall()
    tasks, picker = [], None
    for task_id, sealed, expires_at, seq, goal_id, objective in rows:
        payload = cipher.open_meeting_clarification(principal, task_id, sealed)
        prefix = _INTERRUPTED_PREFIX if payload.startswith(_INTERRUPTED_PREFIX) else _PREFIX
        if not payload.startswith(prefix):
            continue
        saved = json.loads(payload.removeprefix(prefix))
        if saved["call_id"] != str(task_id):
            raise PermissionError("question binding mismatch")
        if saved.get("goal_id"):
            if not goal_id or str(goal_id) != saved["goal_id"]:
                continue
            original = cipher.open_goal(principal, goal_id, objective)
            if original != saved["goal"]:
                raise PermissionError("goal binding mismatch")
        if saved.get("asked") and saved["asked"].get("questions"):
            saved["asked"] = UserQuestions(**saved["asked"])
        else:
            # Legacy workers encoded a failed planning step as an empty clarification.
            saved["asked"] = None
            saved["interruption"] = saved.get("interruption") or {"phase": "unified_agent_step", "reason": "legacy"}
        saved["history"] = tuple(saved["history"])
        pending = PendingQuestion(**saved, expires_at=expires_at)
        if pending.task_choices:
            if seq == 1 and (source_task is None or str(source_task) == pending.call_id):
                picker = pending
            continue
        if source_task is not None and picker is None and pending.call_id != str(source_task):
            continue
        tasks.append(pending)
        if len(tasks) == MAX_SUSPENDED:
            break
    return tuple(tasks), picker


def claim_pending(conn, lease, execution, cipher, pending):
    """A new topic leaves the original prompt available. A real answer consumes it once."""
    with conn.transaction():
        actor, chat, kind, command = _require_owner(conn, lease)
        if (execution.principal.scope != (*lease.key[:2], actor) or (kind, command) != ("private", "model_query")
                or not cipher.credential_is_current(conn, execution.principal, execution.credential_ref)):
            return False
        scope = (*execution.principal.scope, chat)
        if not memory_clear.context_task_current(conn, scope, pending.call_id):
            return False
        row = conn.execute("""
            UPDATE eureka_secrets.meeting_clarifications SET resumed_by=%s
            WHERE (tenant_id,installation_id,task_id,credential_ref)=(%s,%s,%s,%s)
              AND expires_at>%s AND (resumed_by IS NULL OR resumed_by=%s)
            RETURNING task_id
        """, (lease.task_id, *lease.key[:2], pending.call_id, execution.credential_ref,
              execution.received_at, lease.task_id)).fetchone()
        if row:
            goal_controller.resume_goal(conn, lease, execution, cipher, pending)
    if row:
        logger.info("meeting_clarification_loaded", extra=log_fields(
            "meeting_clarification_loaded", source_task_id=pending.call_id,
        ))
    return bool(row)


def discard_expired_pending_questions(conn, tenant, installation):
    """Keep an expired prompt only while a timely follow-up may still need it."""
    conn.execute("""
        DELETE FROM eureka_secrets.meeting_clarifications c
        USING tasks original, event_inbox request
        WHERE (c.tenant_id,c.installation_id)=(%s,%s)
          AND (original.tenant_id,original.installation_id,original.task_id)=(c.tenant_id,c.installation_id,c.task_id)
          AND (request.tenant_id,request.installation_id,request.event_key)=
              (original.tenant_id,original.installation_id,original.event_key)
          AND c.expires_at<=clock_timestamp()
          AND NOT EXISTS (
              SELECT 1 FROM reply_outbox sent
              JOIN eureka_secrets.model_questions q USING (tenant_id, installation_id)
              JOIN tasks followup
                ON (followup.tenant_id,followup.installation_id,followup.task_id)=(q.tenant_id,q.installation_id,q.task_id)
              JOIN event_inbox answer
                ON (answer.tenant_id,answer.installation_id,answer.event_key)=
                   (followup.tenant_id,followup.installation_id,followup.event_key)
              WHERE (sent.tenant_id,sent.installation_id,sent.task_id)=(c.tenant_id,c.installation_id,c.task_id)
                AND sent.template IN (%s,%s) AND sent.destination_ref=request.actor_ref AND sent.conversation_kind='private'
                AND sent.delivery_status IN ('ACCEPTED','DELIVERED') AND sent.accepted_at<answer.received_at
                AND answer.actor_ref=request.actor_ref AND answer.conversation_ref=request.conversation_ref
                AND answer.conversation_kind='private' AND answer.command='model_query'
                AND answer.received_at>request.received_at AND answer.received_at<c.expires_at
                AND q.expires_at>clock_timestamp()
          )
    """, (tenant, installation, TEMPLATE, PRIVATE_NOTICE))
