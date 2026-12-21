"""Format and stage C07 historical group message replies for the original private requester."""
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo

from eureka.tasks.contact_read_reply import GROUP_MESSAGES, stage_lookup_reply
from eureka.tasks.group_read_reply import MAX_DISPLAYED_GROUPS, TEMPLATE as GROUP_READ_TEMPLATE

MAX_DISPLAYED_UNREAD_CHATS = 15
MAX_DISPLAYED_MESSAGES = 15
MAX_DISPLAYED_HITS = 12
SHANGHAI = ZoneInfo("Asia/Shanghai")
_REVIEW_SECTIONS = (
    ("评审结论", ("评审结论：", "评审结论:"), "decision"),
    ("异议", ("异议：", "异议:"), "dissent"),
)
_DISCUSSION_SECTIONS = (
    ("讨论结论", ("结论：", "结论:", "讨论结论：", "讨论结论:"), "decision"),
    _REVIEW_SECTIONS[1],
    ("后续事项", ("后续事项：", "后续事项:", "行动项：", "行动项:", "待办：", "待办:"), "action"),
)
_DIRECT_STATEMENTS = {
    "decision": re.compile(
        r"(?:经讨论[，,]?(?:大家|我们)?(?:一致)?(?:决定|同意)|"
        r"(?:大家|我们)(?:一致|最终)(?:决定|同意)|最终决定|已决定)\s*[：:,，]?\s*\S"
    ),
    "dissent": re.compile(r"我(?:(?:明确)?(?:不同意|反对)|对此有保留)"),
    "action": re.compile(
        r"(?:接下来)?我(?:来|负责|会(?:在[^，,。；;]{1,24}前)?)\s*"
        r"(?:补|整理|更新|提交|发|跟进|确认|核验|复查|检查|测试|修复|安排|协调|汇总|同步|通知)"
    ),
}
_CLAUSE_BOUNDARY = re.compile(r"(?<=[。；;！？!?])")
_UNCERTAIN = re.compile(r"还没|未定|尚未|暂定|待确认|待定|待讨论|可能|如果|拟定|是否|就好了|吗[。！! ]*$")


def _summary_section(snippet, labels):
    text = snippet.strip()
    for title, prefixes, _ in labels:
        if any(text.startswith(prefix) and text[len(prefix):].strip() for prefix in prefixes):
            return title, False
    for clause in _CLAUSE_BOUNDARY.split(text):
        clause = clause.strip()
        if clause.endswith(("?", "？")) or _UNCERTAIN.search(clause):
            continue
        for title, _, kind in labels:
            if _DIRECT_STATEMENTS[kind].match(clause):
                return title, True
    return "其他线索", False


def _summary_hits(hits, kind, inferred_label=None):
    labels = _REVIEW_SECTIONS if kind == "review" else _DISCUSSION_SECTIONS
    sections = {title: [] for title, _, _ in labels}
    titles = {kind: title for title, _, kind in labels}
    sections["其他线索"] = []
    has_unlabelled = set()
    per_section = MAX_DISPLAYED_HITS // len(sections)
    for hit in hits:
        title, unlabelled = _summary_section(hit.snippet, labels)
        if inferred_label and title == "其他线索":
            inferred = titles.get(inferred_label(hit))
            if inferred is not None:
                title, unlabelled = inferred, True
        if len(sections[title]) < per_section:
            sections[title].append(hit)
            if unlabelled:
                has_unlabelled.add(title)
    return {
        (f"{title}相关原话" if title in has_unlabelled else f"原文标注的{title}")
        if title != "其他线索" else title: group
        for title, group in sections.items()
    }


def displayed_message_sections(outcome):
    """Return the order used to number citations in the reply."""
    if outcome.summary_kind:
        labels = dict(outcome.summary_labels)
        return _summary_hits(outcome.hits, outcome.summary_kind, lambda hit: labels.get(hit.open_message_id))
    return {"": outcome.hits[:MAX_DISPLAYED_HITS]}


def displayed_history_sections(outcome):
    labels = dict(outcome.summary_labels)
    return _summary_hits(reversed(outcome.messages), "discussion", lambda item: labels.get(item.resource_ref))


def unclassified_messages(messages, kind):
    labels = _REVIEW_SECTIONS if kind == "review" else _DISCUSSION_SECTIONS
    return tuple(item for item in messages if item.snippet.strip() and _summary_section(item.snippet, labels)[0] == "其他线索")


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


def format_group_messages_reply(outcome, *, authorized: bool, today: date | None = None, summarize=False) -> str:
    label, multi_day = _span_label(outcome.date_range, today)
    group_title = (outcome.group_name or "该群").strip()

    if outcome.status == "invalid_period":
        return "请指定截至今天的日期范围，一次最多查询 14 天的群消息。"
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

    if summarize:
        return _format_history_summary(outcome, group_title, label)

    shown = outcome.messages[-MAX_DISPLAYED_MESSAGES:]
    total = len(outcome.messages)
    count_hint = f"共 {total} 条" if outcome.status == "ok" else f"已拉取 {total} 条"
    anchor = getattr(outcome, "context_anchor", None)
    lines = ([f"群「{group_title}」{label} 的消息上下文（北京时间，最多前后各 3 条）："]
             if anchor else [f"群「{group_title}」{label} 的历史消息（北京时间，{count_hint}）："])
    for number, ev in enumerate(shown, 1):
        if isinstance(ev.occurred_at, datetime):
            local = ev.occurred_at.astimezone(SHANGHAI)
            ts = local.strftime("%m-%d %H:%M") if multi_day else local.strftime("%H:%M")
        else:
            ts = "--:--"
        sender = ev.title or "成员"
        marker = "（所选消息）" if anchor and ev.resource_ref == anchor else ""
        lines.append(f"• 〔{number}〕{ts} {sender}{marker}：{ev.snippet}")

    if outcome.status == "partial":
        lines.append("当前仅显示部分历史消息（超出单次分页上限或上游未返回完整标记），完整记录请查看钉钉群聊。")
    elif total > MAX_DISPLAYED_MESSAGES:
        lines.append(f"仅展示最近 {MAX_DISPLAYED_MESSAGES} 条，完整记录请查看钉钉群聊。")
    return "\n".join(lines)


def _format_history_summary(outcome, group_title, label):
    total = len(outcome.messages)
    lines = [f"群「{group_title}」{label} 的讨论要点（北京时间，已读取 {total} 条消息）："]
    sections = displayed_history_sections(outcome)
    number = 0
    for title, items in sections.items():
        if items:
            lines.append(title)
        for item in items:
            number += 1
            time = item.occurred_at.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S") if item.occurred_at else "--:--"
            lines.append(f"• 〔{number}〕{time} {item.title or '成员'}：{item.snippet}")
    if outcome.status == "partial":
        lines.append("部分历史消息未能读取，摘要仅覆盖已取得的消息。")
    if total > number:
        lines.append(f"引用 {number}/{total} 条已读取消息，可缩小日期范围查看更多原文。")
    return "\n".join(lines)


def stage_group_messages_reply(conn, lease, principal, outcome, credential_ref, cipher, *, summarize=False):
    ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
    authorized = outcome.status in ok_statuses and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    message = format_group_messages_reply(outcome, authorized=authorized, summarize=summarize)
    stage_lookup_reply(
        conn, lease, principal, message, credential_ref if authorized else None,
        cipher, template=GROUP_READ_TEMPLATE, group_kind=GROUP_MESSAGES,
    )


def group_card_summary(status, has_results, success):
    """Delivery eligibility alone says nothing about whether a search matched."""
    if status == "ok":
        return success if has_results else "未找到相关消息"
    return {
        "no_match": "未找到相关消息",
        "group_not_found": "未找到指定群",
        "clarify_group": "请确认目标群",
        "group_partial": "群查询结果不完整",
        "partial": "消息查询结果不完整",
    }.get(status, "消息查询未完成")


def format_message_search_reply(outcome, *, authorized: bool, today: date | None = None,
                                todo_selection: bool = False) -> str:
    text = _format_search(outcome, authorized=authorized, today=today, todo_selection=todo_selection)
    if authorized and getattr(outcome, "sender_name_only", False):
        return "仅按发送人姓名筛选，无法区分同名同事。\n" + text
    return text


def _format_search(outcome, *, authorized, today, todo_selection):
    if outcome.keyword is None:
        return _format_mentions(outcome, authorized=authorized, today=today)
    label, _ = _span_label(outcome.date_range, today)
    keyword = (outcome.keyword or "").strip()
    group_title = (outcome.group_name or "").strip()
    sender_filter = (outcome.sender_name or "").strip()

    if not authorized:
        if outcome.status == "unavailable":
            return "暂时无法搜索聊天消息，请稍后重试。"
        return "搜索聊天消息需要有效的个人授权，请检查权限或发送 /authorize。"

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

    scope_desc = f"群「{group_title}」" if group_title else "可见会话"
    sender_desc = f"发件人「{sender_filter}」" if sender_filter else ""
    filter_desc = f"{scope_desc}{('中' + sender_desc) if sender_desc else ''}"

    if outcome.status == "no_match" or (outcome.status == "ok" and not outcome.hits):
        return f"在 {label} 的{filter_desc}中没有找到包含「{keyword}」的消息（北京时间）。"
    if outcome.status == "partial" and not outcome.hits:
        if outcome.review_unverified:
            return "本次搜索没有可引用的消息，评审结论和异议仍待核实。"
        return (
            f"在 {label} 的{filter_desc}中暂未命中包含「{keyword}」的消息（搜索超出单次分页上限，结果不完整，"
            "建议缩小日期范围、指定具体群名或换更精确的关键词重试）。"
        )

    sections = displayed_message_sections(outcome)
    total = len(outcome.hits)
    count_hint = f"命中 {total} 条" if outcome.status == "ok" else f"已命中 {total} 条（部分结果）"
    terms = f"「{keyword}」"
    if outcome.followup_keyword:
        terms += f"，并按引用「{outcome.followup_keyword}」续查"
    if todo_selection:
        lines = [f"{scope_desc}中有 {total} 条可转为待办的相关消息。回复「第 1 条」或其他编号选择："]
    else:
        lines = [f"在 {label} 的{filter_desc}中搜索{terms}（北京时间，{count_hint}）："]
    number = 0
    for title, hits in sections.items():
        if title and hits:
            lines.append(title)
        elif title and not hits and title != "其他线索":
            lines.append(f"本次检索的消息中未找到{title}。")
        for hit in hits:
            number += 1
            local = hit.occurred_at.astimezone(SHANGHAI)
            ts = local.strftime("%Y-%m-%d %H:%M:%S")
            source_prefix = ""
            if not group_title:
                chat_label = f"单聊·{hit.conversation_title}" if hit.single_chat else hit.conversation_title
                source_prefix = f"[{chat_label}] "
            lines.append(f"• 〔{number}〕{ts} {source_prefix}{hit.sender}：{hit.snippet}")

    if (not todo_selection and number > 1 and outcome.status == "ok" and outcome.group_ref
            and outcome.group_name and outcome.date_range and all(
                not hit.single_chat and hit.open_conversation_id == outcome.group_ref and hit.open_message_id
                for hits in sections.values() for hit in hits)):
        lines.append("如需引用某条消息，请回复「第 1 条」或其他编号选择，并说明要做什么。")
    if outcome.review_unverified:
        lines.append("找到讨论线索，评审结论和异议仍待核实。")
    elif outcome.status == "partial":
        lines.append("当前搜索结果不完整，可缩小时间范围或指定群名以更精准定位。")
    if outcome.summary_kind and total > number:
        lines.append(f"本次展示 {number}/{total} 条命中消息，可补充更具体的关键词或日期缩小范围。")
    elif total > number and outcome.status == "ok":
        lines.append(f"仅展示最新的 {MAX_DISPLAYED_HITS} 条命中消息，可补充更具体的关键词或日期缩小范围。")
    return "\n".join(lines)


def stage_message_search_reply(conn, lease, principal, outcome, credential_ref, cipher, *, todo_selection=False):
    ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
    authorized = outcome.status in ok_statuses and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    message = format_message_search_reply(outcome, authorized=authorized, todo_selection=todo_selection)
    stage_lookup_reply(
        conn, lease, principal, message, credential_ref if authorized else None,
        cipher, template=GROUP_READ_TEMPLATE, group_kind=GROUP_MESSAGES,
    )


def _format_mentions(outcome, *, authorized: bool, today: date | None = None) -> str:
    label, multi_day = _span_label(outcome.date_range, today)
    mentions_only = outcome.keyword is None
    keyword = (outcome.keyword or "").strip()
    group_title = (outcome.group_name or "").strip()
    sender_filter = (outcome.sender_name or "").strip()
    query_desc = "查询 @ 你的消息" if mentions_only else "搜索聊天消息"

    if not authorized:
        if outcome.status == "unavailable":
            return f"暂时无法{query_desc}，请稍后重试。"
        return f"{query_desc}需要有效的个人授权，请检查权限或发送 /authorize。"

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

    scope_desc = f"群「{group_title}」" if group_title else "可见会话"
    sender_desc = f"发件人「{sender_filter}」" if sender_filter else ""
    filter_desc = f"{scope_desc}{('中' + sender_desc) if sender_desc else ''}"
    message_desc = "@ 你的消息" if mentions_only else f"包含「{keyword}」的消息"

    if outcome.status == "no_match" or (outcome.status == "ok" and not outcome.hits):
        return f"在 {label} 的{filter_desc}中没有找到{message_desc}（北京时间）。"
    if outcome.status == "partial" and not outcome.hits:
        return (
            f"在 {label} 的{filter_desc}中暂未命中{message_desc}（结果不完整，"
            "可缩小日期范围或指定具体群名重试）。"
        )

    shown = outcome.hits[:MAX_DISPLAYED_HITS]
    total = len(outcome.hits)
    count_hint = f"命中 {total} 条" if outcome.status == "ok" else f"已命中 {total} 条（部分结果）"
    search_label = query_desc if mentions_only else f"搜索「{keyword}」"
    lines = [f"在 {label} 的{filter_desc}中{search_label}（北京时间，{count_hint}）："]
    for hit in shown:
        local = hit.occurred_at.astimezone(SHANGHAI)
        ts = local.strftime("%m-%d %H:%M") if multi_day else local.strftime("%H:%M")
        source_prefix = ""
        if not group_title:
            chat_label = f"单聊·{hit.conversation_title}" if hit.single_chat else hit.conversation_title
            source_prefix = f"[{chat_label}] "
        lines.append(f"• {ts} {source_prefix}{hit.sender}：{hit.snippet}")

    if outcome.status == "partial":
        lines.append("当前仅显示部分搜索结果，可缩小时间范围或指定群名重试。")
    elif total > MAX_DISPLAYED_HITS:
        scope_tip = "指定群名或日期" if mentions_only else "补充更具体的关键词或日期"
        lines.append(f"仅展示最新的 {MAX_DISPLAYED_HITS} 条命中消息，可{scope_tip}缩小范围。")
    return "\n".join(lines)


def format_unread_chats_reply(outcome, *, authorized: bool, today: date | None = None) -> str:
    if not authorized:
        if outcome.status == "unavailable":
            return "暂时无法查询未读会话，请稍后重试。"
        return "查询未读会话需要有效的个人授权，请检查权限或发送 /authorize。"

    if outcome.status == "no_match" or not outcome.conversations:
        if outcome.exclude_muted:
            return "当前没有未读会话（已排除免打扰会话）。"
        return "当前没有未读会话。"

    ref_year = today.year if type(today) is date else datetime.now(SHANGHAI).year
    shown = outcome.conversations[:MAX_DISPLAYED_UNREAD_CHATS]
    total = len(outcome.conversations)
    muted_note = "（已排除免打扰）" if outcome.exclude_muted else ""
    lines = [f"当前有 {total} 个未读会话{muted_note}："]
    for conv in shown:
        kind = "单聊" if conv.single_chat else "群聊"
        meta: list[str] = []
        if conv.unread_count is not None:
            meta.append(f"{conv.unread_count} 条未读")
        if conv.muted:
            meta.append("免打扰")
        if isinstance(conv.last_message_at, datetime):
            local = conv.last_message_at.astimezone(SHANGHAI)
            fmt = "%m-%d %H:%M" if local.year == ref_year else "%Y-%m-%d %H:%M"
            meta.append(f"最近消息 {local.strftime(fmt)}")
        suffix = f"（{' · '.join(meta)}）" if meta else ""
        lines.append(f"• [{kind}] {conv.title}{suffix}")

    if total > MAX_DISPLAYED_UNREAD_CHATS:
        lines.append(f"仅展示前 {MAX_DISPLAYED_UNREAD_CHATS} 个未读会话。")
    lines.append("仅展示有未读消息的会话列表，不会将消息标记为已读。")
    return "\n".join(lines)
