"""Stage and consume a short-lived calendar result for the original private task."""
from datetime import date, datetime, time
import re
from zoneinfo import ZoneInfo

from eureka.tasks.ai_card_stream import escape_card_markdown
from eureka.tasks.leases import finish_with_reply

TEMPLATE = "calendar_read_v1"
# Shared private-only Outbox transport. Keep the persisted template name for compatibility.
PRIVATE_NOTICE = "message_todo_notice_v1"
MESSAGE_TODO_NOTICE = PRIVATE_NOTICE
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



def literal_calendar_card_text(text):
    # Escape explicit markup and neutralize URL/email autolinking for provider values.
    safe = re.sub(r"(?i)\bwww\.", "www．", text.replace("://", "：//").replace("@", "＠"))
    return escape_card_markdown(safe)


def ordered_calendar_events(result, date_range):
    multi_day = date_range is not None and date_range[0] != date_range[1]
    return sorted(result.events, key=_event_sort_key) if multi_day else result.events


def displayed_calendar_refs(result, date_range):
    if result.status != "ok" or not 1 <= len(result.events) <= 10:
        return []
    refs = [event.ref for event in ordered_calendar_events(result, date_range)]
    return refs if all(refs) and len(set(refs)) == len(refs) else []


def format_calendar_reply(result, *, authorized: bool,
                          date_range: tuple[date, date] | None = None, today: date | None = None, card: bool = False) -> str:
    label, multi_day = _range_label(date_range, today)
    subject = f"{label}" if label == "今天" else f"{label} "
    video_only = bool(getattr(result, "video_only", False))
    if authorized:
        if result.status == "partial" and not result.events:
            lines = [f"{subject}主日历查询不完整，暂未查到可展示的{'视频会议' if video_only else '日程'}，无法确认是否空闲。"]
        elif result.status == "no_match":
            if video_only:
                lines = [f"{subject}主日历没有标记为钉钉视频会议的日程（北京时间）。"]
            else:
                lines = [f"{subject}主日历没有日程（北京时间）。"]
        else:
            if video_only:
                lines = [f"{subject}主日历中标记为钉钉视频会议的日程（北京时间）。"]
                ordered = ordered_calendar_events(result, date_range)
                for idx, event in enumerate(ordered[:10], 1):
                    if isinstance(event.start, datetime):
                        when = event.start.astimezone(ZONE).strftime("%m-%d %H:%M")
                    else:
                        when = f"{event.start.strftime('%m-%d')} 全天"
                    title = "".join(c if c.isprintable() else " " for c in event.summary)[:100].strip()
                    if card:
                        title = literal_calendar_card_text(title)
                    lines.append(f"〔{idx}〕{when} {title or '未命名视频会议'}")
                lines.append("如需入会信息，可说「查看第一场视频会议的入会信息」。")
            else:
                lines = [f"{subject}主日历的日程（北京时间）。"]
                ordered = ordered_calendar_events(result, date_range)
                numbered = date_range is not None and bool(displayed_calendar_refs(result, date_range))
                for position, event in enumerate(ordered[:10], 1):
                    if isinstance(event.start, datetime):
                        local = event.start.astimezone(ZONE)
                        when = local.strftime("%m-%d %H:%M") if multi_day else local.strftime("%H:%M")
                    else:
                        when = f"{event.start.strftime('%m-%d')} 全天" if multi_day else "全天"
                    title = "".join(c if c.isprintable() else " " for c in event.summary)[:100].strip()
                    if card:
                        title = literal_calendar_card_text(title)
                    marker = f"{position}）" if numbered else "• "
                    lines.append(f"{marker}{when} {title or '未命名日程'}")
            if result.status == "partial" or len(result.events) > 10:
                lines.append("这里只显示部分结果，完整日程请查看钉钉日历。")
    elif result.status == "denied":
        lines = [f"{label}的{'视频会议' if video_only else '日程'}读取缺少有效授权，请检查权限或发送 /authorize。"]
    else:
        lines = [f"暂时无法读取{label}的{'视频会议' if video_only else '日程'}，请稍后重试。"]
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


def stage_calendar_message(conn, lease, principal, message, credential_ref, cipher):
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, message)
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref, sealed))
    finish_with_reply(conn, lease, template=TEMPLATE, status="SUCCEEDED" if credential_ref is not None else "FAILED")
