"""A private inbox boundary for short-term context; never a write-control command."""
import json

COMMAND = "clear_private_memory"
WORD = "/clear"
TEMPLATE = "memory_cleared_v1"
MESSAGE = "已重置当前私聊的短期上下文。已发出的业务确认卡和已执行的操作不受影响。"


def lock_context_scope(conn, scope):
    """Match model ingress, clear, and question-choice ordering."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                 (json.dumps(["eureka-inbox", *scope]),))


def after_latest_clear(alias):
    """Static SQL for an inbox row alias controlled by the caller, never user input."""
    return f"""NOT EXISTS (
        SELECT 1 FROM event_inbox AS reset
        WHERE (reset.tenant_id,reset.installation_id,reset.actor_ref,reset.conversation_ref)=
              ({alias}.tenant_id,{alias}.installation_id,{alias}.actor_ref,{alias}.conversation_ref)
          AND reset.conversation_kind='private' AND reset.command='{COMMAND}'
          AND reset.received_at>={alias}.received_at
    )"""


def context_task_current(conn, scope, task_id):
    return conn.execute(f"""
        SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
        WHERE (t.tenant_id,t.installation_id,e.actor_ref,e.conversation_ref,t.task_id)=(%s,%s,%s,%s,%s)
          AND e.conversation_kind='private' AND e.command='model_query'
          AND {after_latest_clear("e")}
    """, (*scope, task_id)).fetchone() is not None


def handoff_context_current(conn, key):
    """Gate unissued planner handoffs only, never previously staged business proposals."""
    return not conn.execute(f"""
        SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
        WHERE (t.tenant_id,t.installation_id,t.task_id)=(%s,%s,%s)
          AND (
              NOT {after_latest_clear("e")}
              OR EXISTS (
                  SELECT 1 FROM eureka_secrets.agent_goals g
                  JOIN tasks root ON (root.tenant_id,root.installation_id,root.task_id)=
                                     (g.tenant_id,g.installation_id,g.goal_id)
                  JOIN event_inbox origin ON (origin.tenant_id,origin.installation_id,origin.event_key)=
                                             (root.tenant_id,root.installation_id,root.event_key)
                  WHERE (g.tenant_id,g.installation_id,g.current_task)=(t.tenant_id,t.installation_id,t.task_id)
                    AND NOT {after_latest_clear("origin")}
              )
          )
    """, key).fetchone()


def complete_clear(conn, event, task_id):
    scope = (event.tenant_id, event.installation_id, task_id)
    conn.execute("""
        UPDATE tasks SET status='SUCCEEDED' WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
    """, scope)
    conn.execute("""
        INSERT INTO reply_outbox (tenant_id,installation_id,task_id,destination_ref,conversation_kind,template)
        VALUES (%s,%s,%s,%s,'private',%s)
    """, (*scope, event.actor_ref, TEMPLATE))
