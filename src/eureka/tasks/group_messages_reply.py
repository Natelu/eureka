"""Format and stage C07 historical group message replies for the original private requester."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from eureka.tasks.contact_read_reply import stage_lookup_reply
from eureka.tasks.group_read_reply import MAX_DISPLAYED_GROUPS, TEMPLATE as GROUP_READ_TEMPLATE

MAX_DISPLAYED_MESSAGES = 15
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _span_label(date_range: tuple[date, date] | None, today: date | None = None) -> tuple[str, bool]:
    if date_range is None:
        return "今天", False
    start_day, end_day = date_range
    ref = today if type(today) is date else datetime.now(SHANGHAI).date()
    if start_day == end_day == ref:
        return "今天", False
    if start_day == end_day:
        return start_day.isoformat(), False
    return f"{start_day.isoformat()} 至 {end_day.isoformat()}", True


def format_group_messages_reply(outcome, *, authorized: bool, today: date | None = None) -> str:
    label, multi_day = _span_label(outcome.date_range, today)
    group_title = (outcome.group_name or "该群").strip()

    if not authorized:
        if outcome.status == "unavailable":
            return "暂时无法读取群历史消息，请稍后重试。"
        return "读取群历史消息需要有效的个人授权，请检查权限或发送 /authorize。"

    if outcome.status == "group_not_found":
        return f"在你可见的本组织内部群中未找到「{group_title}」，请核对群名后重试。"

    if outcome.status in ("clarify_group", "group_partial"):
        header = (
            f"找到多个与「{group_title}」相关的内部群，请明确完整群名后重试："
            if outcome.status == "clarify_group"
            else f"「{group_title}」的群查询结果不完整，请用更精确的完整群名重试："
        )
        lines = [header]
        for cand in outcome.group_candidates[:MAX_DISPLAYED_GROUPS]:
            hint = f"（{cand.hint}）" if cand.hint else ""
            lines.append(f"• {cand.label}{hint}")
        if len(outcome.group_candidates) > MAX_DISPLAYED_GROUPS:
            lines.append("此处仅显示部分候选群，请补充更准确的群名。")
        return "\n".join(lines)

    if outcome.status == "no_match" or (outcome.status == "ok" and not outcome.messages):
        return f"群「{group_title}」在 {label} 没有查到历史消息（北京时间）。"

    shown = outcome.messages[-MAX_DISPLAYED_MESSAGES:]
    total = len(outcome.messages)
    count_hint = f"共 {total} 条" if outcome.status == "ok" else f"已拉取 {total} 条"
    lines = [f"群「{group_title}」{label} 的历史消息（北京时间，{count_hint}）："]
    for ev in shown:
        if isinstance(ev.occurred_at, datetime):
            local = ev.occurred_at.astimezone(SHANGHAI)
            ts = local.strftime("%m-%d %H:%M") if multi_day else local.strftime("%H:%M")
        else:
            ts = "--:--"
        sender = ev.title or "成员"
        lines.append(f"• {ts} {sender}：{ev.snippet}")

    if outcome.status == "partial":
        lines.append("当前仅显示部分历史消息（超出单次分页上限或上游未返回完整标记），完整记录请查看钉钉群聊。")
    elif total > MAX_DISPLAYED_MESSAGES:
        lines.append(f"仅展示最近 {MAX_DISPLAYED_MESSAGES} 条，完整记录请查看钉钉群聊。")
    return "\n".join(lines)


def stage_group_messages_reply(conn, lease, principal, outcome, credential_ref, cipher):
    ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
    authorized = outcome.status in ok_statuses and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    message = format_group_messages_reply(outcome, authorized=authorized)
    stage_lookup_reply(
        conn, lease, principal, message, credential_ref if authorized else None,
        cipher, template=GROUP_READ_TEMPLATE,
    )
