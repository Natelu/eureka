"""Control the latest Agent request in the employee's private chat."""

CANCEL = "cancel_model_query"
PAUSE = "pause_model_query"
RESUME = "resume_model_query"

COMMAND_WORDS = {
    "/cancel-request": CANCEL, "撤回上一条请求": CANCEL,
    "/pause-request": PAUSE, "暂停上一条请求": PAUSE,
    "/resume-request": RESUME, "继续上一条请求": RESUME,
}
_TEMPLATES = {
    CANCEL: ("model_query_cancelled_v1", "model_query_not_cancelled_v1"),
    PAUSE: ("model_query_paused_v1", "model_query_not_paused_v1"),
    RESUME: ("model_query_resumed_v1", "model_query_not_resumed_v1"),
}
REPLIES = {
    "model_query_cancelled_v1": "已撤回上一条办公请求。",
    "model_query_not_cancelled_v1": "上一条办公请求无法撤回，可能正在提交结果，或此会话没有可撤回的请求。",
    "model_query_paused_v1": "已收到暂停请求。正在处理的任务会在可恢复的检查点暂停，可在原请求过期前发送 /resume-request 继续。",
    "model_query_not_paused_v1": "上一条办公请求无法暂停，可能正在提交结果或已过期。",
    "model_query_resumed_v1": "上一条办公请求已恢复处理。",
    "model_query_not_resumed_v1": "没有可恢复的上一条办公请求，或该请求已过期。请重新发送办公请求。",
}
REPLY_COMMANDS = {template: command for command, templates in _TEMPLATES.items() for template in templates}


class CheckpointPaused(Exception):
    """The Worker released its lease after persisting a resumable checkpoint."""


def park_at_checkpoint(conn, lease):
    """Park after the caller has locked and verified the current lease."""
    paused = conn.execute("""
        UPDATE tasks SET status='PAUSED', pause_requested=false, checkpoint_paused=true
        WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
          AND status='RUNNING' AND pause_requested AND NOT read_card_dispatched
        RETURNING task_id
    """, lease.key).fetchone()
    if paused is not None:
        _sync_goal(conn, lease.key, "PAUSED")
        conn.execute("""
            UPDATE jobs SET lease_token=NULL, lease_until=NULL
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, lease.key)
    return paused is not None


def _sync_goal(conn, key, state):
    # The caller already locked the private task. Never move an unrelated suspended goal.
    conn.execute("""
        UPDATE eureka_secrets.agent_goals SET state=%s
        WHERE (tenant_id,installation_id,current_task)=(%s,%s,%s) AND state IN ('ACTIVE','PAUSED')
    """, (state, *key))


def control_pending_request(conn, event, control_task_id):
    scope = (event.tenant_id, event.installation_id)
    command = event.command
    expected = {CANCEL: ["QUEUED", "PAUSED", "RUNNING"], PAUSE: ["QUEUED", "RUNNING"],
                RESUME: ["PAUSED", "RUNNING"]}[command]
    latest = conn.execute("""
        SELECT t.task_id,t.status
        FROM jobs j JOIN tasks t USING (tenant_id, installation_id, task_id)
        WHERE (t.tenant_id,t.installation_id)=(%s,%s)
          AND t.status=ANY(%s::text[])
          AND (j.lease_token IS NULL OR (t.status='RUNNING' AND NOT t.read_card_dispatched))
          AND (NOT %s OR t.status='PAUSED' OR t.pause_requested)
          AND (%s OR EXISTS (
              SELECT 1 FROM eureka_secrets.model_questions q
              WHERE (q.tenant_id,q.installation_id,q.task_id)=(t.tenant_id,t.installation_id,t.task_id)
                AND q.expires_at>clock_timestamp()
          ))
          AND t.task_id=(
              SELECT earlier.task_id
              FROM tasks earlier JOIN event_inbox e USING (tenant_id, installation_id, event_key)
              JOIN event_inbox control
                  ON (e.tenant_id,e.installation_id)=(control.tenant_id,control.installation_id)
              WHERE (e.tenant_id,e.installation_id)=(%s,%s) AND control.event_key=%s
                AND e.actor_ref=%s AND e.conversation_ref=%s
                AND e.conversation_kind='private' AND e.command='model_query'
                AND e.received_at < control.received_at
              ORDER BY e.received_at DESC, earlier.task_id DESC LIMIT 1
          )
        FOR UPDATE OF j,t SKIP LOCKED
    """, (*scope, expected, command == RESUME, command == CANCEL, *scope,
          event.event_key, event.actor_ref, event.conversation_ref)).fetchone()
    success, unavailable = _TEMPLATES[command]
    cancelled_request_id = None
    if latest is not None:
        key = (*scope, latest[0])
        running = latest[1] == "RUNNING" and command != CANCEL
        status = "RUNNING" if running else {CANCEL: "CANCELLED", PAUSE: "PAUSED", RESUME: "QUEUED"}[command]
        conn.execute("""
            UPDATE tasks SET status=%s, pause_requested=%s
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, (status, running and command == PAUSE, *key))
        if not running:
            _sync_goal(conn, key, "ACTIVE" if status == "QUEUED" else status)
        if command == CANCEL:
            cancelled_request_id = latest[0]
            conn.execute("DELETE FROM jobs WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)", key)
            conn.execute("""
                DELETE FROM eureka_secrets.model_questions WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
            """, key)

    conn.execute("""
        UPDATE tasks SET status='SUCCEEDED', cancelled_request_id=%s
        WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
    """, (cancelled_request_id, *scope, control_task_id))
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref, conversation_kind, template)
        VALUES (%s,%s,%s,%s,'private',%s)
    """, (*scope, control_task_id, event.actor_ref, success if latest is not None else unavailable))


def expire_paused_requests(conn, tenant, installation):
    """Keep paused tasks out of the queue after their encrypted payload expires or is revoked."""
    conn.execute("""
        WITH paused AS (
            SELECT j.tenant_id,j.installation_id,j.task_id
            FROM jobs j JOIN tasks t USING (tenant_id,installation_id,task_id)
            WHERE (j.tenant_id,j.installation_id)=(%s,%s) AND t.status='PAUSED'
              AND NOT EXISTS (
                  SELECT 1 FROM eureka_secrets.model_questions q
                  WHERE (q.tenant_id,q.installation_id,q.task_id)=(j.tenant_id,j.installation_id,j.task_id)
                    AND q.expires_at>clock_timestamp()
              )
            FOR UPDATE OF j,t SKIP LOCKED
        ), expired AS (
            UPDATE tasks t SET status='EXPIRED' FROM paused p
            WHERE (t.tenant_id,t.installation_id,t.task_id)=(p.tenant_id,p.installation_id,p.task_id)
            RETURNING t.tenant_id,t.installation_id,t.task_id
        ), blocked AS (
            UPDATE eureka_secrets.agent_goals g SET state='BLOCKED' FROM expired e
            WHERE (g.tenant_id,g.installation_id,g.current_task)=(e.tenant_id,e.installation_id,e.task_id)
              AND g.state='PAUSED'
        )
        DELETE FROM jobs j USING expired e
        WHERE (j.tenant_id,j.installation_id,j.task_id)=(e.tenant_id,e.installation_id,e.task_id)
    """, (tenant, installation))
