"""Durable best-effort message sticker projection and isolated animation dispatcher."""
from contextlib import contextmanager
from dataclasses import dataclass
import logging
from threading import Thread
from time import sleep
from uuid import uuid4

import psycopg

from eureka.agent.activity import PHASES, activity_sink
from eureka.agent.telemetry import log_fields

logger = logging.getLogger(__name__)
DEFAULT_FRAMES = ("◐", "◓", "◑", "◒")


@dataclass(frozen=True)
class ActivitySettings:
    frames: tuple[str, ...] = DEFAULT_FRAMES
    interval: float = 3.0

    @classmethod
    def from_env(cls, env):
        frames = tuple(v.strip() for v in env.get("EUREKA_ACTIVITY_FRAMES", "").split(",") if v.strip())
        if not 2 <= len(frames) <= 8 or any(len(v) > 4 or not v.isprintable() for v in frames):
            frames = DEFAULT_FRAMES
        try:
            interval = float(env.get("EUREKA_ACTIVITY_INTERVAL_SECONDS", "3"))
        except ValueError:
            interval = 3.0
        return cls(frames, interval if 2 <= interval <= 10 else 3.0)


@contextmanager
def runtime_activity(conn, lease, *, enabled=False):
    """Publish only the leased turn's current semantic stage. Fail open safely."""
    if not enabled:
        yield
        return
    previous = None
    disabled = False

    def update(phase, count):
        nonlocal previous, disabled
        if disabled or previous == (phase, count):
            return
        try:
            with conn.transaction():
                row = conn.execute("""
                    UPDATE message_activity a SET phase=%s,item_count=%s,done=false,
                        next_at=CASE WHEN a.done THEN clock_timestamp() ELSE a.next_at END
                    WHERE (a.tenant_id,a.installation_id,a.task_id)=(%s,%s,%s) AND NOT a.disabled
                      AND EXISTS (SELECT 1 FROM jobs j JOIN tasks t USING(tenant_id,installation_id,task_id)
                        WHERE (j.tenant_id,j.installation_id,j.task_id)=(a.tenant_id,a.installation_id,a.task_id)
                          AND j.lease_token=%s AND j.lease_until>clock_timestamp() AND t.status='RUNNING')
                    RETURNING a.task_id
                """, (phase, count, *lease.key, lease.token)).fetchone()
            disabled = row is None
            previous = (phase, count)
        except psycopg.Error:
            disabled = True
            logger.warning("message_activity_stage_unavailable", extra=log_fields(
                "message_activity_stage_unavailable", task_id=lease.task_id, outcome="FAILED",
            ))

    with activity_sink(update):
        update("understand", None)
        yield


def _state_label(status, phase, count, goal, child_status, delivery, lease_live, stale):
    """Return (label, animate, done). Never certify a business write from transport."""
    if status == "CANCELLED":
        return "⏹ 已取消", False, True
    if status == "PAUSED":
        return "⏸ 已暂停", False, True
    if status == "WAITING_AUTH":
        return "⏳ 等待授权", False, True
    if delivery in {"UNKNOWN", "FAILED"}:
        return "⚠️ 投递未确认", False, True
    if delivery in {"ACCEPTED", "DELIVERED"}:
        if goal == "WAITING_INPUT":
            return "⏳ 等待补充", False, True
        if goal == "WAITING_SELECTION":
            return "⏳ 等待选择", False, True
        if goal == "INTERRUPTED":
            return "⚠️ 已中断", False, True
        if child_status == "WAITING_CONFIRMATION":
            return ("⚠️ 状态待确认", False, True) if stale else ("⏳ 等待确认", False, False)
        if status in {"FAILED", "UNKNOWN"} or goal == "BLOCKED":
            return "⚠️ 本轮未完成", False, True
        return "✅ 已回复", False, True
    if stale:
        return "⚠️ 状态待确认", False, True
    if status == "QUEUED":
        return "收到", False, False
    if status == "RUNNING":
        if not lease_live:
            return "等待恢复", False, False
        if phase == "found_docs" and type(count) is int:
            return f"找到{count}篇文档", True, False
        return PHASES.get(phase, "理解请求"), True, False
    if status in {"FAILED", "UNKNOWN"} and delivery is None:
        return "⚠️ 本轮未完成", False, True
    if delivery in {"PENDING", "SENDING"}:
        return "正在回复", True, False
    if goal in {"PROPOSAL_QUEUED", "WAITING_SELECTION", "WAITING_INPUT", "INTERRUPTED"}:
        return "整理交互结果", True, False
    return "本轮结束", False, True


def _write_state_label(status, ledger, confirmation, result, lease_live, stale):
    """A proposal receipt is not a write result. Follow the durable write child."""
    if status == "CANCELLED":
        return "⏹ 已取消", False, True
    if status == "EXPIRED":
        return "⌛ 确认已过期", False, True
    if result in {"FAILED", "UNKNOWN"}:
        return "⚠️ 结果投递未确认", False, True
    if result in {"ACCEPTED", "DELIVERED"}:
        if status == "SUCCEEDED" and ledger == "VERIFIED":
            return "✅ 已完成", False, True
        return "⚠️ 本轮未完成", False, True
    if stale:
        return "⚠️ 状态待确认", False, True
    if status == "WAITING_CONFIRMATION":
        if confirmation in {"ACCEPTED", "DELIVERED"}:
            # Quiet polling, not animation; the confirmation callback may
            # queue this child without ever running the parent model again.
            return "⏳ 等待确认", False, False
        if confirmation in {"FAILED", "UNKNOWN"}:
            return "⚠️ 投递未确认", False, True
        return "准备确认", True, False
    if status == "WAITING_AUTH":
        return "⏳ 等待授权", False, True
    if status in {"QUEUED", "RUNNING"}:
        if status == "RUNNING" and not lease_live:
            return "等待恢复", False, False
        return ("执行并核验" if ledger is not None else "准备确认"), True, False
    if result in {"PENDING", "SENDING"} or ledger == "VERIFIED":
        return "正在回复", True, False
    if status in {"FAILED", "UNKNOWN"}:
        return "⚠️ 本轮未完成", False, True
    return "本轮结束", False, True


def deliver_activity_one(conn, tenant, installation, sender, settings=ActivitySettings()):
    """Single claim per source, bounded network work outside business transactions."""
    with conn.transaction():
        # The previous process may have sent a frame before losing its claim.
        # Never replay an ambiguous reaction or allow a stale worker to overwrite it.
        conn.execute("""
            UPDATE message_activity SET disabled=true,done=true,claim_token=NULL,claim_until=NULL
            WHERE (tenant_id,installation_id)=(%s,%s) AND claim_token IS NOT NULL
              AND claim_until<=clock_timestamp()
        """, (tenant,installation))
        row = conn.execute("""
            SELECT a.task_id,a.phase,a.item_count,a.last_label,a.frame,e.conversation_ref,e.event_key,
                   t.status,g.state,child.status,delivery.delivery_status,
                   COALESCE(j.lease_until>clock_timestamp(),false),
                   e.received_at<clock_timestamp()-interval '10 minutes',
                   write_child.status,write_child.ledger,write_child.confirmation,
                   write_child.result,write_child.lease_live
            FROM message_activity a
            JOIN tasks t USING(tenant_id,installation_id,task_id)
            JOIN event_inbox e USING(tenant_id,installation_id,event_key)
            JOIN installations i USING(tenant_id,installation_id)
            LEFT JOIN jobs j USING(tenant_id,installation_id,task_id)
            LEFT JOIN eureka_secrets.agent_goals g
              ON (g.tenant_id,g.installation_id,g.current_task)=(a.tenant_id,a.installation_id,a.task_id)
            LEFT JOIN tasks child ON (child.tenant_id,child.installation_id,child.task_id)
                =(g.tenant_id,g.installation_id,g.child_task)
            -- The direct handoff event is durable even after the mutable goal
            -- expires, advances to another turn, or is cleaned up. Do not infer
            -- ancestry from a shared trace alone; bind the exact source and actor.
            LEFT JOIN LATERAL (
                SELECT wt.status,w.status AS ledger,
                       confirmation.delivery_status AS confirmation,
                       result.delivery_status AS result,
                       COALESCE(wj.lease_until>clock_timestamp(),false) AS lease_live
                FROM event_inbox we JOIN tasks wt USING(tenant_id,installation_id,event_key)
                LEFT JOIN write_operations w ON
                    (w.tenant_id,w.installation_id,w.task_id,w.actor_ref,w.conversation_ref)=
                    (wt.tenant_id,wt.installation_id,wt.task_id,we.actor_ref,we.conversation_ref)
                LEFT JOIN jobs wj ON (wj.tenant_id,wj.installation_id,wj.task_id)=
                    (wt.tenant_id,wt.installation_id,wt.task_id)
                LEFT JOIN reply_outbox confirmation ON
                    (confirmation.tenant_id,confirmation.installation_id,confirmation.task_id)=
                    (wt.tenant_id,wt.installation_id,wt.task_id)
                    AND confirmation.template IN ('calendar_confirmation_v1','todo_confirmation_v1')
                    AND confirmation.destination_ref=e.actor_ref AND confirmation.conversation_kind='private'
                LEFT JOIN LATERAL (
                    SELECT o.delivery_status FROM reply_outbox o
                    WHERE (o.tenant_id,o.installation_id,o.task_id)=(wt.tenant_id,wt.installation_id,wt.task_id)
                      AND o.template IN ('calendar_verified_v1','todo_verified_v1',
                          'calendar_failed_v1','calendar_unknown_v1','todo_failed_v1','todo_unknown_v1')
                      AND o.destination_ref=e.actor_ref AND o.conversation_kind='private'
                    ORDER BY o.created_at DESC,o.template LIMIT 1
                ) result ON true
                WHERE (we.tenant_id,we.installation_id,we.actor_ref,we.conversation_ref)=
                      (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)
                  AND we.conversation_kind='private' AND wt.trace_id=COALESCE(t.trace_id,t.task_id)
                  AND ((we.command='calendar_write' AND we.event_key='model-calendar:'||a.task_id::text)
                    OR (we.command='todo_write' AND we.event_key='model-todo:'||a.task_id::text))
                ORDER BY we.event_key LIMIT 1
            ) write_child ON true
            LEFT JOIN LATERAL (
                SELECT o.delivery_status FROM reply_outbox o
                WHERE (o.tenant_id,o.installation_id)=(a.tenant_id,a.installation_id)
                  AND o.task_id IN (a.task_id,g.child_task)
                  AND o.destination_ref=e.actor_ref AND o.conversation_kind='private'
                ORDER BY o.created_at DESC,o.template LIMIT 1
            ) delivery ON true
            WHERE (a.tenant_id,a.installation_id)=(%s,%s) AND i.active
              AND e.conversation_kind='private' AND e.command='model_query'
              AND NOT a.done AND NOT a.disabled AND a.next_at<=clock_timestamp()
              AND a.claim_token IS NULL
            ORDER BY a.next_at,a.task_id LIMIT 1 FOR UPDATE OF a SKIP LOCKED
        """, (tenant, installation)).fetchone()
        if row is None:
            return False
        (task, phase, count, prior, frame, conversation, message, status, goal, child_status,
         delivery, lease_live, stale, write_status, ledger, confirmation, result, write_lease) = row
        key = (tenant, installation, task)
        token = uuid4()
        if write_status is not None:
            label, animate, done = _write_state_label(write_status, ledger, confirmation, result, write_lease, stale)
        else:
            label, animate, done = _state_label(status, phase, count, goal, child_status, delivery, lease_live, stale)
        if animate:
            label = f"{settings.frames[frame % len(settings.frames)]} {label}"
        conn.execute("""
            UPDATE message_activity SET claim_token=%s,claim_until=clock_timestamp()+interval '30 seconds'
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, (token,*key))
    # Two workers cannot simultaneously own a sticker. If a transport outcome
    # is uncertain, stop updating instead of blindly replaying a reaction.
    outcome = "ACCEPTED"
    if prior != label:
        try:
            outcome = sender.replace_activity_emotion(conversation, message, prior, label)
        except Exception:
            outcome = "UNKNOWN"
    if outcome != "ACCEPTED":
        done = True
        logger.info("message_activity_delivery", extra=log_fields(
            "message_activity_delivery", task_id=task,
            outcome=outcome if outcome in {"FAILED", "UNKNOWN"} else "UNKNOWN",
        ))
    with conn.transaction():
        conn.execute("""
            UPDATE message_activity SET
                last_label=CASE WHEN %s='ACCEPTED' THEN %s ELSE last_label END,
                frame=CASE WHEN %s THEN (frame+1)%%1024 ELSE frame END,
                done=CASE WHEN %s<>'ACCEPTED' THEN true
                          WHEN %s AND phase=%s AND item_count IS NOT DISTINCT FROM %s
                            AND EXISTS (SELECT 1 FROM tasks t WHERE
                               (t.tenant_id,t.installation_id,t.task_id)=(message_activity.tenant_id,message_activity.installation_id,message_activity.task_id)
                               AND t.status=%s)
                          THEN true ELSE false END,
                disabled=(%s<>'ACCEPTED'),claim_token=NULL,claim_until=NULL,
                next_at=clock_timestamp()+%s*interval '1 second'
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s) AND claim_token=%s
        """, (outcome,label,animate,outcome,done,phase,count,status,outcome,settings.interval,*key,token))
    return True


def start_activity_dispatcher(dsn, tenant, installation, sender, settings):
    """Dedicated worker thread: IM I/O cannot stall the runtime or Outbox."""
    def loop():
        while True:
            try:
                with psycopg.connect(dsn, connect_timeout=3) as conn:
                    while True:
                        worked = deliver_activity_one(conn, tenant, installation, sender, settings)
                        sleep(0.75 if worked else 0.6)
            except psycopg.Error:
                logger.warning("message_activity_dispatcher_database_unavailable")
                sleep(3)
            except Exception:
                logger.warning("message_activity_dispatcher_unavailable")
                sleep(3)
    thread = Thread(target=loop, name="eureka-message-activity", daemon=True)
    thread.start()
    return thread
