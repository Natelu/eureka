"""Unified group message history, slot/keyword search, evidence extraction, and summarization.

Shared across private chat (`gateway_messages`, `model_query`) and group chat
(`gateway_group_interaction`, `group_interaction`) while each caller enforces
its own conversation privacy and reply-audience policy.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import re
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource
from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource,
    MAX_MESSAGE_HISTORY_DAYS,
    MESSAGE_PAGE_BUDGET,
    MessageSearchHit,
    list_group_history_hits_mcp,
    query_message_hits_mcp,
)
from eureka.workplace.entities import Candidate
from eureka.workplace.message_text import strip_eureka_address
from eureka.workplace.query import DateRange, parse_query
from eureka.workplace.retrieval import Evidence, SearchRequest, SearchScope, retrieve

if TYPE_CHECKING:
    from eureka.tasks.group_intent import GroupSearchSlots

SHANGHAI = ZoneInfo("Asia/Shanghai")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)")

ENTITY_PATTERNS = {
    "email": re.compile(r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I),
    "phone": PHONE_RE,
    "url": re.compile(r"https?://[^\s<>]+", re.I),
    "code": re.compile(
        r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{0,11}[-_]?[0-9][A-Z0-9]*(?:[-_][A-Z0-9]+)*(?![A-Za-z0-9])",
        re.I,
    ),
}


@dataclass(frozen=True)
class GroupMessageEvidence:
    """Normalized group message item shared by search, history, and summarization."""

    content: str = field(repr=False)
    time: datetime | None = None
    sender: str = field(default="", repr=False)
    message_id: str = ""


@dataclass(frozen=True)
class GroupResolution:
    status: str
    group_id: str | None = field(default=None, repr=False)
    group_name: str = field(default="", repr=False)
    candidates: tuple[Candidate, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class GroupHistoryResult:
    status: str
    group_id: str | None = field(default=None, repr=False)
    group_name: str = field(default="", repr=False)
    messages: tuple[Evidence, ...] = field(default=(), repr=False)
    group_candidates: tuple[Candidate, ...] = field(default=(), repr=False)
    date_range: tuple[date, date] | None = None
    span_label: str = ""


@dataclass(frozen=True)
class GroupSlotSearchResult:
    status: str
    evidence: tuple[GroupMessageEvidence, ...] = ()
    used_fallback: str = field(default="", repr=False)
    searched_keywords: tuple[str, ...] = field(default=(), repr=False)
    span_label: str = ""
    sort_by: str = "relevance"


def format_span_label(start_utc: datetime, end_utc: datetime) -> str:
    s_day = start_utc.astimezone(SHANGHAI).date()
    e_day = max(start_utc, end_utc - timedelta(microseconds=1)).astimezone(SHANGHAI).date()
    if s_day == e_day:
        return s_day.isoformat()
    return f"{s_day.isoformat()} 至 {e_day.isoformat()}"


def _normalize_message_text(text: str) -> str:
    body = " ".join(text.split())
    return strip_eureka_address(body).removeprefix("/ask ").removesuffix(" 由 AI 代发").strip()


def is_trigger_message(
    message_id: str,
    snippet: str,
    *,
    question: str,
    trigger_message_id: str = "",
    trigger_open_message_id: str = "",
) -> bool:
    if message_id and message_id in (trigger_message_id, trigger_open_message_id):
        return True
    # The Stream msgId and DWS openMessageId can differ, including on queued legacy requests.
    body = _normalize_message_text(snippet)
    return bool(body) and body == _normalize_message_text(question)


def resolve_visible_group(
    principal,
    settings,
    access_token: str,
    group_name: str,
    *,
    grant_is_current: Callable[[], bool],
    deadline: float | None = None,
    expected_group_ref: str | None = None,
) -> GroupResolution:
    """Resolve one visible internal group name via C06 with strict ambiguity and fence checks."""
    query = parse_query({"kind": "group", "name": group_name})
    group_source = DwsGroupMcpSource(principal, settings, access_token, grant_is_current, deadline=deadline)
    group_res = group_source.resolve(query)
    if not grant_is_current() or group_res.status == "denied":
        return GroupResolution("denied", group_name=query.name)
    if group_res.status == "unavailable":
        return GroupResolution("unavailable", group_name=query.name)
    if group_res.status == "no_match":
        return GroupResolution("group_not_found", group_name=query.name)
    if group_res.status == "clarify":
        return GroupResolution("clarify_group", group_name=query.name, candidates=group_res.candidates)
    if group_res.status == "partial":
        if not group_res.candidates:
            return GroupResolution("group_not_found", group_name=query.name)
        return GroupResolution("group_partial", group_name=query.name, candidates=group_res.candidates)
    if group_res.status != "resolved" or len(group_res.candidates) != 1:
        return GroupResolution("unavailable", group_name=query.name)

    target = group_res.candidates[0]
    if expected_group_ref is not None and target.ref != expected_group_ref:
        return GroupResolution("unavailable", group_name=query.name)
    return GroupResolution("ok", group_id=target.ref, group_name=target.label, candidates=(target,))


def read_group_history_core(
    principal,
    settings,
    access_token: str,
    *,
    grant_is_current: Callable[[], bool],
    start_utc: datetime,
    end_utc: datetime,
    group_id: str | None = None,
    group_name: str | None = None,
    expected_group_ref: str | None = None,
    bot_user_ref: str | None = None,
    page_budget: int = MESSAGE_PAGE_BUDGET,
    deadline: float | None = None,
    exclude_trigger: Callable[[str, str], bool] | None = None,
    date_range: tuple[date, date] | None = None,
    span_label: str = "",
) -> GroupHistoryResult:
    """Read bounded group history by trusted group_id (group chat) or resolved group_name (private chat)."""
    resolved_id = group_id
    resolved_label = (group_name or "").strip()

    if resolved_id is None:
        if not resolved_label:
            raise ValueError("group_id or group_name is required")
        resolution = resolve_visible_group(
            principal,
            settings,
            access_token,
            resolved_label,
            grant_is_current=grant_is_current,
            deadline=deadline,
            expected_group_ref=expected_group_ref,
        )
        if resolution.status != "ok" or not resolution.group_id:
            return GroupHistoryResult(
                resolution.status,
                group_name=resolution.group_name,
                group_candidates=resolution.candidates,
                date_range=date_range,
                span_label=span_label,
            )
        resolved_id = resolution.group_id
        resolved_label = resolution.group_name
    elif expected_group_ref is not None and resolved_id != expected_group_ref:
        return GroupHistoryResult("unavailable", group_name=resolved_label, date_range=date_range, span_label=span_label)

    scope = SearchScope(principal.tenant, principal.installation, "message", resolved_id)
    dates = DateRange(start_utc, end_utc, SHANGHAI.key)
    msg_source = DwsGroupMessagesMcpSource(
        principal,
        settings,
        resolved_id,
        access_token,
        grant_is_current,
        deadline=deadline,
        bot_user_ref=bot_user_ref,
    )
    search_res = retrieve(msg_source, principal, SearchRequest(scope, dates), page_budget=page_budget)
    if not grant_is_current() or search_res.status == "denied":
        return GroupHistoryResult("denied", resolved_id, resolved_label, date_range=date_range, span_label=span_label)
    if search_res.status in ("unavailable", "unsupported"):
        return GroupHistoryResult(
            "unavailable", resolved_id, resolved_label, date_range=date_range, span_label=span_label,
        )

    filtered = [
        item for item in search_res.items
        if item.scope == scope and (exclude_trigger is None or not exclude_trigger(item.resource_ref, item.snippet))
    ]
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    ordered = sorted(filtered, key=lambda ev: (ev.occurred_at or epoch, ev.resource_ref))
    return GroupHistoryResult(
        search_res.status,
        resolved_id,
        resolved_label,
        messages=tuple(ordered),
        date_range=date_range,
        span_label=span_label,
    )


def filter_scoped_group_hits(
    hits: Iterable[MessageSearchHit],
    *,
    group_id: str,
    slots: GroupSearchSlots,
    exclude_trigger: Callable[[str, str], bool] | None = None,
    text_keywords: tuple[str, ...] = (),
) -> list[MessageSearchHit]:
    entity = ENTITY_PATTERNS.get(slots.entity_type)
    keywords = tuple(keyword.casefold() for keyword in text_keywords)
    out: list[MessageSearchHit] = []
    for row in hits:
        if row.single_chat or row.open_conversation_id != group_id:
            continue
        if exclude_trigger is not None and exclude_trigger(row.open_message_id, row.snippet):
            continue
        if slots.msg_type != "all" and slots.msg_type not in getattr(row, "msg_types", frozenset()):
            continue
        if entity and not entity.search(row.snippet):
            continue
        if keywords and not any(keyword in row.snippet.casefold() for keyword in keywords):
            continue
        out.append(row)
    return out


def search_group_slots_core(
    *,
    principal,
    settings,
    access_token: str,
    group_id: str,
    slots: GroupSearchSlots,
    start_utc: datetime,
    end_utc: datetime,
    grant_is_current: Callable[[], bool],
    bot_user_ref: str | None = None,
    exclude_trigger: Callable[[str, str], bool] | None = None,
    query_hits_fn: Callable | None = None,
    list_history_hits_fn: Callable | None = None,
) -> GroupSlotSearchResult:
    """Search one verified group with multi-keyword, fallback, entity, and history-fallback support."""
    query_fn = query_hits_fn or query_message_hits_mcp
    list_history_fn = list_history_hits_fn or list_group_history_hits_mcp
    now_utc = datetime.now(timezone.utc)
    bounded_end = min(end_utc, now_utc)
    span_label = format_span_label(start_utc, bounded_end)
    if start_utc >= bounded_end:
        return GroupSlotSearchResult(
            "no_match", (), searched_keywords=slots.keywords, span_label=span_label, sort_by=slots.sort_by,
        )

    scoped = {
        "principal": principal,
        "settings": settings,
        "access_token": access_token,
        "resolved_group_id": group_id,
        "end_utc": bounded_end,
        "grant_is_current": grant_is_current,
        "sender_name": slots.sender_name,
        "bot_user_ref": bot_user_ref,
        "focus_pattern": ENTITY_PATTERNS.get(slots.entity_type),
    }

    def material_from_hits(result, *, text_keywords=(), truncated=False):
        if not grant_is_current() or result.status == "denied":
            return GroupSlotSearchResult("denied")
        if result.status not in ("ok", "partial", "no_match"):
            return GroupSlotSearchResult(result.status)
        matched = filter_scoped_group_hits(
            result.hits, group_id=group_id, slots=slots,
            exclude_trigger=exclude_trigger, text_keywords=text_keywords,
        )
        evidence = tuple(
            GroupMessageEvidence(row.snippet, row.occurred_at, row.sender, row.open_message_id)
            for row in matched
        )
        status = "partial" if truncated or result.status == "partial" else ("ok" if evidence else "no_match")
        return GroupSlotSearchResult(status, evidence, span_label=span_label, sort_by="latest")

    def history(*, message_budget=None, text_keywords=()):
        hist_start = max(start_utc, bounded_end - timedelta(days=MAX_MESSAGE_HISTORY_DAYS))
        result = list_history_fn(
            **scoped, start_utc=hist_start, msg_type=slots.msg_type, page_budget=3, message_budget=message_budget,
        )
        return material_from_hits(result, text_keywords=text_keywords, truncated=hist_start > start_utc)

    if slots.mention_me:
        result = query_fn(**scoped, start_utc=start_utc, keyword=None, page_budget=3)
        return material_from_hits(result, text_keywords=slots.keywords)

    if not slots.keywords:
        return history(message_budget=30 if slots.entity_type != "none" else None)

    by_id: dict[str, MessageSearchHit] = {}
    match_counts: dict[str, int] = {}
    partial = False
    for kw in slots.keywords:
        if not grant_is_current():
            return GroupSlotSearchResult("denied")
        res = query_fn(**scoped, keyword=kw, start_utc=start_utc, page_budget=2)
        if not grant_is_current() or res.status == "denied":
            return GroupSlotSearchResult("denied")
        if res.status == "unavailable":
            return GroupSlotSearchResult("unavailable")
        if res.status == "partial":
            partial = True
        for row in filter_scoped_group_hits(res.hits, group_id=group_id, slots=slots, exclude_trigger=exclude_trigger):
            by_id.setdefault(row.open_message_id, row)
            match_counts[row.open_message_id] = match_counts.get(row.open_message_id, 0) + 1

    used_fallback = ""
    if not by_id and slots.fallback_keyword:
        if not grant_is_current():
            return GroupSlotSearchResult("denied")
        fb_res = query_fn(**scoped, keyword=slots.fallback_keyword, start_utc=start_utc, page_budget=2)
        if not grant_is_current() or fb_res.status == "denied":
            return GroupSlotSearchResult("denied")
        if fb_res.status == "unavailable":
            return GroupSlotSearchResult("unavailable")
        if fb_res.status == "partial":
            partial = True
        for row in filter_scoped_group_hits(fb_res.hits, group_id=group_id, slots=slots, exclude_trigger=exclude_trigger):
            by_id.setdefault(row.open_message_id, row)
            match_counts[row.open_message_id] = 1
        if by_id:
            used_fallback = slots.fallback_keyword

    if not by_id and slots.sender_name and bounded_end - start_utc <= timedelta(days=3):
        return history(message_budget=30, text_keywords=slots.keywords if slots.entity_type == "none" else ())

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    if slots.sort_by == "latest":
        ordered = sorted(by_id.values(), key=lambda r: r.occurred_at or epoch, reverse=True)
    else:
        ordered = sorted(
            by_id.values(),
            key=lambda r: (match_counts.get(r.open_message_id, 1), r.occurred_at or epoch),
            reverse=True,
        )

    evidence = tuple(
        GroupMessageEvidence(row.snippet, row.occurred_at, row.sender, row.open_message_id)
        for row in ordered
    )
    status = "partial" if partial else ("ok" if evidence else "no_match")
    return GroupSlotSearchResult(
        status,
        evidence,
        used_fallback=used_fallback,
        searched_keywords=slots.keywords,
        span_label=span_label,
        sort_by=slots.sort_by,
    )


def extract_evidence(items: Iterable[object], *, max_items: int | None = None) -> tuple[GroupMessageEvidence, ...]:
    """Normalize Evidence, MessageSearchHit, or GroupMessageEvidence into ordered text evidence."""
    normalized: list[GroupMessageEvidence] = []
    for item in items:
        if isinstance(item, GroupMessageEvidence):
            text = item.content
            when = item.time
            sender = item.sender
            msg_id = item.message_id
        elif isinstance(item, Evidence):
            text = item.snippet
            when = item.occurred_at
            sender = item.title
            msg_id = item.resource_ref
        elif isinstance(item, MessageSearchHit):
            text = item.snippet
            when = item.occurred_at
            sender = item.sender
            msg_id = item.open_message_id
        else:
            text = getattr(item, "content", getattr(item, "snippet", ""))
            when = getattr(item, "time", getattr(item, "occurred_at", None))
            sender = getattr(item, "sender", getattr(item, "title", ""))
            msg_id = getattr(item, "message_id", getattr(item, "open_message_id", getattr(item, "resource_ref", "")))
        if isinstance(text, str) and text.strip():
            normalized.append(GroupMessageEvidence(text, when, sender or "", msg_id or ""))
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    ordered = sorted(normalized, key=lambda ev: (ev.time is not None, ev.time or epoch, ev.message_id))
    if max_items is not None and len(ordered) > max_items:
        return tuple(ordered[-max_items:])
    return tuple(ordered)


def summarize_evidence(
    items: Iterable[object],
    *,
    summarizer,
    title: str = "本群消息总结",
    span_label: str = "",
    partial: bool = False,
) -> str:
    """Summarize bounded message evidence with one shared LLM contract and section layout."""
    from eureka.agent.group_summary import MAX_EVIDENCE, SUMMARY_SECTIONS
    from eureka.agent.planner import PlanningFailed

    evidence = extract_evidence(items)
    if not evidence:
        return (
            "本次未在已读取的消息里找到结果，读取范围不完整。"
            if partial
            else "这段时间未找到可用的文字消息。"
        )
    qualifiers = [span_label] if span_label else []
    if partial or len(evidence) > MAX_EVIDENCE:
        qualifiers.append("部分消息")
    bounded = list(evidence[-MAX_EVIDENCE:])
    try:
        points = summarizer.summarize(bounded)
    except PlanningFailed:
        return "暂时无法生成总结，请稍后重试。"
    if not points:
        return "这些消息里没有识别到有明确依据的结论、待办或未决问题。"
    sections = []
    for section in SUMMARY_SECTIONS:
        lines = [f"• {point.text}" for point in points if point.section == section]
        if lines:
            sections.append("\n".join([section, *lines]))
    header = f"{title}（{'，'.join(qualifiers)}）" if qualifiers else title
    return "\n\n".join([header, *sections])


class GroupMessageService:
    """Unified facade over group resolution, history reading, slot search, and summarization."""

    resolve_group = staticmethod(resolve_visible_group)
    read_history = staticmethod(read_group_history_core)
    search_slots = staticmethod(search_group_slots_core)
    extract_evidence = staticmethod(extract_evidence)
    summarize_evidence = staticmethod(summarize_evidence)
