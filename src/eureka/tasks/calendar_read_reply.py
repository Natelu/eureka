"""Stage and consume a short-lived calendar result for the original private task."""
from datetime import datetime
from zoneinfo import ZoneInfo

from eureka.tasks.leases import finish_with_reply

TEMPLATE = "calendar_read_v1"


def stage_calendar_reply(conn, lease, principal, result, credential_ref, cipher):
    authorized = result.status in {"ok", "no_match", "partial"} and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    if authorized:
        if result.status == "no_match":
            lines = ["今天主日历没有日程（北京时间）。"]
        else:
            lines = ["今天主日历的日程（北京时间）。"]
            zone = ZoneInfo("Asia/Shanghai")
            for event in result.events[:10]:
                start = event.start.astimezone(zone).strftime("%H:%M") if isinstance(event.start, datetime) else "全天"
                title = "".join(c if c.isprintable() else " " for c in event.summary)[:100].strip()
                lines.append(f"• {start} {title or '未命名日程'}")
            if result.status == "partial" or len(result.events) > 10:
                lines.append("这里只显示部分结果，完整日程请查看钉钉日历。")
    elif result.status == "denied":
        lines = ["今天的日程读取缺少有效授权，请检查权限或发送 /authorize。"]
    else:
        lines = ["暂时无法读取今天的日程，请稍后重试。"]
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, "\n".join(lines))
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref if authorized else None, sealed))
    finish_with_reply(conn, lease, template=TEMPLATE, status="SUCCEEDED" if authorized else "FAILED")


def take_calendar_reply(conn, principal, task_id, cipher):
    row = conn.execute("""
        DELETE FROM eureka_secrets.calendar_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s AND p.task_id=%s
          AND e.command='model_query' AND e.conversation_kind='private' AND p.expires_at>clock_timestamp()
          AND ((t.status='SUCCEEDED' AND p.credential_ref IS NOT NULL)
            OR (t.status='FAILED' AND p.credential_ref IS NULL))
        RETURNING p.credential_ref, p.ciphertext
    """, (*principal.scope, task_id)).fetchone()
    if row is None or (row[0] is not None and not cipher.credential_is_current(conn, principal, row[0])):
        return None
    return cipher.open_calendar_reply(principal, task_id, row[1])
