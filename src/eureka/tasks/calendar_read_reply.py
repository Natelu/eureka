"""Stage and consume a short-lived calendar result for the original private task."""
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from eureka.tasks.leases import finish_with_reply

TEMPLATE = "calendar_read_v1"
MESSAGE_TODO_NOTICE = "message_todo_notice_v1"
ZONE = ZoneInfo("Asia/Shanghai")


def _range_label(date_range: tuple[date, date] | None, today: date | None) -> tuple[str, bool]:
    if date_range is None:
        return "今天", False
    start_day, end_day = date_range
    reference = today if type(today) is date else datetime.now(ZONE).date()
    if start_day == end_day == reference:
        return "今天", False
    if start_day == end_day:
        return start_day.isoformat(), False
    return f"{start_day.isoformat()} 至 {end_day.isoformat()}", True


def _event_sort_key(event):
    if isinstance(event.start, datetime):
        return event.start.astimezone(ZONE), 1
    return datetime.combine(event.start, time.min, ZONE), 0


def displayed_calendar_order(events, date_range):
    if date_range and date_range[0] != date_range[1]:
        return sorted(events, key=_event_sort_key)
    return events


def format_calendar_reply(result, *, authorized: bool,
                          date_range: tuple[date, date] | None = None, today: date | None = None) -> str:
    label, multi_day = _range_label(date_range, today)
    subject = f"{label}" if label == "今天" else f"{label} "
    if authorized and getattr(result, "video_only", False):
        ordered = displayed_calendar_order(result.events, date_range)
        lines = [f"{subject}主日历中标记为钉钉视频会议的日程（北京时间）"]
        for i, event in enumerate(ordered[:10], 1):
            if isinstance(event.start, datetime):
                when = event.start.astimezone(ZONE).strftime("%m-%d %H:%M")
            else:
                when = event.start.strftime("%m-%d 全天")
            title = " ".join(event.summary.split())[:100] or "未命名会议"
            lines.append(f"〔{i}〕{when} {title}")
        if result.status == "partial" or len(ordered) > 10:
            lines.append("结果不完整，请缩小查询日期范围后再查看入会信息。")
        elif not ordered:
            lines.append("未找到带有钉钉视频会议标记的日程。")
        else:
            lines.append("可继续问“第一场视频会议的入会信息”。")
        return "\n".join(lines)
    if authorized:
        if result.status == "partial" and not result.events:
            lines = [f"{subject}主日历查询不完整，暂未查到可展示的日程，无法确认是否空闲。"]
        elif result.status == "no_match":
            lines = [f"{subject}主日历没有日程（北京时间）。"]
        else:
            lines = [f"{subject}主日历的日程（北京时间）。"]
            ordered = displayed_calendar_order(result.events, date_range)
            for i, event in enumerate(ordered[:10], 1):
                if isinstance(event.start, datetime):
                    local = event.start.astimezone(ZONE)
                    when = local.strftime("%m-%d %H:%M") if multi_day else local.strftime("%H:%M")
                else:
                    when = f"{event.start.strftime('%m-%d')} 全天" if multi_day else "全天"
                title = "".join(c if c.isprintable() else " " for c in event.summary)[:100].strip()
                lines.append(f"〔{i}〕{when} {title or '未命名日程'}")
            if result.status == "partial" or len(result.events) > 10:
                lines.append("这里只显示部分结果，完整日程请查看钉钉日历。")
            elif ordered:
                lines.append("可继续问“第一条日程详情”。")
    elif result.status == "denied":
        lines = [f"{label}的日程读取缺少有效授权，请检查权限或发送 /authorize。"]
    else:
        lines = [f"暂时无法读取{label}的日程，请稍后重试。"]
    return "\n".join(lines)


def stage_calendar_reply(conn, lease, principal, result, credential_ref, cipher, *,
                         date_range: tuple[date, date] | None = None, today: date | None = None):
    authorized = result.status in {"ok", "no_match", "partial"} and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    message = format_calendar_reply(result, authorized=authorized, date_range=date_range, today=today)
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, message)
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref if authorized else None, sealed))
    finish_with_reply(conn, lease, template=TEMPLATE, status="SUCCEEDED" if authorized else "FAILED")


def stage_calendar_notice(conn, lease, principal, message: str, credential_ref, cipher, *, ok=True,
                          template=TEMPLATE):
    """Stage an encrypted private calendar notice (e.g. disambiguation or no-match message)."""
    current = credential_ref is not None and cipher.credential_is_current(conn, principal, credential_ref)
    authorized = ok and current
    if credential_ref is not None and not current:
        message = "个人授权已失效，请重新授权后再试。"
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, message)
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref if current else None, sealed))
    finish_with_reply(conn, lease, template=template, status="SUCCEEDED" if authorized else "FAILED")


def take_calendar_reply(conn, principal, task_id, cipher):
    row = conn.execute("""
        DELETE FROM eureka_secrets.calendar_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s AND p.task_id=%s
          AND e.command='model_query' AND e.conversation_kind='private' AND p.expires_at>clock_timestamp()
          AND ((t.status='SUCCEEDED' AND p.credential_ref IS NOT NULL)
            OR t.status='FAILED')
        RETURNING p.credential_ref, p.ciphertext
    """, (*principal.scope, task_id)).fetchone()
    if row is None or (row[0] is not None and not cipher.credential_is_current(conn, principal, row[0])):
        return None
    return cipher.open_calendar_reply(principal, task_id, row[1])
