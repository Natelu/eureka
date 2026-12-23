"""Stage and consume a short-lived calendar result for the original private task."""
from datetime import date, datetime, time, timedelta
import re
from zoneinfo import ZoneInfo

from eureka.tasks.ai_card_stream import escape_card_markdown, numbered, result_count
from eureka.tasks.leases import finish_with_reply
from eureka.tasks.reply_content import encode_reply_content, decode_reply_content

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


def calendar_overview(result, date_range):
    """Only summarize verified intervals; merge overlaps and avoid implying free time."""
    if result.status not in {"ok", "no_match"} or getattr(result, "video_only", False):
        return ""
    if not result.events:
        return "主日历在查询范围内没有已安排的日程；其他日历和未登记的安排未核实。"
    intervals, all_day = [], 0
    bounds = None
    if date_range:
        bounds = (datetime.combine(date_range[0], time.min, ZONE),
                  datetime.combine(date_range[1] + timedelta(days=1), time.min, ZONE))
    for event in result.events:
        if isinstance(event.start, datetime) and isinstance(event.end, datetime):
            start, end = event.start.astimezone(ZONE), event.end.astimezone(ZONE)
            if bounds:
                start, end = max(start, bounds[0]), min(end, bounds[1])
            if start < end:
                intervals.append((start, end))
        else:
            all_day += 1
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    minutes = int(sum((end - start).total_seconds() for start, end in merged) // 60)
    duration = f"{minutes // 60}小时{minutes % 60}分钟" if minutes >= 60 else f"{minutes}分钟"
    text = f"主日历有 {len(result.events)} 项日程，计时日程合计占用约 {duration}（重叠时段不重复计算）。"
    if all_day:
        text += f"另有 {all_day} 项全天或未明确时段的日程，不能据此认定剩余时间空闲。"
    return text + "其他日历及未登记的安排未核实。"


def format_calendar_reply(result, *, authorized: bool,
                          date_range: tuple[date, date] | None = None, today: date | None = None,
                          card: bool = False, presentation: str | None = None) -> str:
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
            ordered = ordered_calendar_events(result, date_range)
            count = result_count(len(ordered), "场" if video_only else "项", partial=result.status == "partial")
            heading = "主日历中标记为钉钉视频会议的日程" if video_only else "主日历的日程"
            lines = [f"{subject}{heading}（北京时间，{count}）："]
            selectable = date_range is not None and bool(displayed_calendar_refs(result, date_range))
            for position, event in enumerate(ordered[:10], 1):
                if isinstance(event.start, datetime):
                    local = event.start.astimezone(ZONE)
                    when = local.strftime("%m-%d %H:%M") if multi_day or video_only else local.strftime("%H:%M")
                else:
                    when = f"{event.start.strftime('%m-%d')} 全天" if multi_day or video_only else "全天"
                title = "".join(c if c.isprintable() else " " for c in event.summary)[:100].strip()
                title = title or ("未命名视频会议" if video_only else "未命名日程")
                text = f"{when} {literal_calendar_card_text(title) if card else title}"
                lines.append(numbered(position, text) if selectable else f"• {text}")
            if len(ordered) > 10:
                lines.append(f"仅展示前 10 {'场' if video_only else '项'}，完整日程请查看钉钉日历。")
            elif result.status == "partial":
                lines.append("这里只显示部分结果，完整日程请查看钉钉日历。")
            if video_only and selectable:
                lines.append("如需入会信息，可说「查看第一场视频会议的入会信息」。")
    elif result.status == "denied":
        lines = [f"{label}的{'视频会议' if video_only else '日程'}读取缺少有效授权，请检查权限或发送 /authorize。"]
    else:
        lines = [f"暂时无法读取{label}的{'视频会议' if video_only else '日程'}，请稍后重试。"]
    if authorized and presentation == "calendar_overview":
        overview = calendar_overview(result, date_range)
        if overview:
            lines = [overview, "", *lines]
    return "\n".join(lines)


def stage_calendar_reply(conn, lease, principal, result, credential_ref, cipher, *,
                         date_range: tuple[date, date] | None = None, today: date | None = None,
                         presentation: str | None = None):
    authorized = result.status in {"ok", "no_match", "partial"} and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    message = format_calendar_reply(result, authorized=authorized, date_range=date_range, today=today,
                                    presentation=presentation)
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, encode_reply_content(message))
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
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, encode_reply_content(message))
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
    return decode_reply_content(cipher.open_calendar_reply(principal, task_id, row[1]))


def stage_calendar_message(conn, lease, principal, message, credential_ref, cipher):
    sealed = cipher.seal_calendar_reply(principal, lease.task_id, encode_reply_content(message))
    conn.execute("""
        INSERT INTO eureka_secrets.calendar_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref, sealed))
    finish_with_reply(conn, lease, template=TEMPLATE, status="SUCCEEDED" if credential_ref is not None else "FAILED")
