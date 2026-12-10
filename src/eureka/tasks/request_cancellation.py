"""Cancel the latest unclaimed Agent request in the submitting employee's private chat."""

COMMAND = "cancel_model_query"
VERB = "/cancel-request"
REPLIES = {
    "model_query_cancelled_v1": "已撤回上一条尚未开始的办公请求。",
    "model_query_not_cancelled_v1": "上一条办公请求无法撤回，可能已开始处理，或此会话没有可撤回的请求。",
}


def cancel_pending_request(conn, event, cancellation_task_id):
    scope = (event.tenant_id, event.installation_id)
    latest = conn.execute("""
        SELECT t.task_id
        FROM jobs j JOIN tasks t USING (tenant_id, installation_id, task_id)
        WHERE (t.tenant_id,t.installation_id)=(%s,%s)
          AND t.status='QUEUED' AND j.lease_token IS NULL
          AND t.task_id=(
              SELECT earlier.task_id
              FROM tasks earlier JOIN event_inbox e USING (tenant_id, installation_id, event_key)
              JOIN event_inbox cancellation
                  ON (e.tenant_id,e.installation_id)=(cancellation.tenant_id,cancellation.installation_id)
              WHERE (e.tenant_id,e.installation_id)=(%s,%s) AND cancellation.event_key=%s
                AND e.actor_ref=%s AND e.conversation_ref=%s
                AND e.conversation_kind='private' AND e.command='model_query'
                AND e.received_at < cancellation.received_at
              ORDER BY e.received_at DESC, earlier.task_id DESC LIMIT 1
          )
        FOR UPDATE OF j,t SKIP LOCKED
    """, (*scope, *scope, event.event_key, event.actor_ref, event.conversation_ref)).fetchone()
    template = "model_query_not_cancelled_v1"
    if latest is not None:
        key = (*scope, latest[0])
        conn.execute("""
            UPDATE tasks SET status='CANCELLED' WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, key)
        conn.execute("DELETE FROM jobs WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)", key)
        conn.execute("""
            DELETE FROM eureka_secrets.model_questions WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, key)
        template = "model_query_cancelled_v1"
    conn.execute("""
        UPDATE tasks SET status='SUCCEEDED' WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
    """, (*scope, cancellation_task_id))
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref, conversation_kind, template)
        VALUES (%s,%s,%s,%s,'private',%s)
    """, (*scope, cancellation_task_id, event.actor_ref, template))
