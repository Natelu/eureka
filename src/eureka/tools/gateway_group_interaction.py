"""Read only the conversation bound by the trusted group event."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re

from eureka.integrations.dingtalk.dws_group_details import GroupDetailResult, fetch_group_detail_mcp
from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource,
    MAX_MESSAGE_HISTORY_DAYS,
    MAX_SEARCH_DAYS,
    fetch_messages_by_ids_mcp,
    list_group_history_hits_mcp,
    query_message_hits_mcp,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.group_intent import (
    PHONE_RE, SHANGHAI, GroupDateWindowError, GroupSearchSlots, resolve_slot_window, this_week_window,
)
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.workplace.message_text import strip_eureka_address
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import SearchRequest, SearchScope, retrieve


@dataclass(frozen=True)
class GroupEvidence:
    content: str = field(repr=False)
    time: datetime | None = None
    sender: str = field(default="", repr=False)


@dataclass(frozen=True)
class GroupMaterial:
    status: str
    evidence: tuple[GroupEvidence, ...] = ()
    credential: object = None
    used_fallback: str = field(default="", repr=False)
    searched_keywords: tuple[str, ...] = field(default=(), repr=False)
    span_label: str = ""
    sort_by: str = "relevance"
    detail: GroupDetailResult | None = field(default=None, repr=False)


def _format_span(start_utc: datetime, end_utc: datetime) -> str:
    s_day = start_utc.astimezone(SHANGHAI).date()
    e_day = max(start_utc, end_utc - timedelta(microseconds=1)).astimezone(SHANGHAI).date()
    if s_day == e_day:
        return s_day.isoformat()
    return f"{s_day.isoformat()} 至 {e_day.isoformat()}"


def _summary_span(request, start: datetime, end: datetime, now: datetime) -> str:
    if request.last_24_hours and end - start == timedelta(hours=24):
        return "近 24 小时"
    if not (request.start and request.end):
        return "本周"
    span = _format_span(start, end)
    today = now.astimezone(SHANGHAI).date()
    if span == today.isoformat():
        return "今日"
    if span == (today - timedelta(days=1)).isoformat():
        return "昨日"
    week_start, _ = this_week_window(now)
    if start == week_start and (end - timedelta(microseconds=1)).astimezone(SHANGHAI).date() == today:
        return "本周"
    return span


def _message_text(text: str) -> str:
    body = " ".join(text.split())
    return strip_eureka_address(body).removeprefix("/ask ").removesuffix(" 由 AI 代发").strip()


def _is_trigger(request, message_id: str, snippet: str) -> bool:
    if message_id and message_id in (request.trigger_message_id, request.trigger_open_message_id):
        return True
    # The Stream msgId and DWS openMessageId can differ, including on queued legacy requests.
    body = _message_text(snippet)
    return bool(body) and body == _message_text(request.question)


_ENTITIES = {
    "email": re.compile(r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I),
    "phone": PHONE_RE,
    "url": re.compile(r"https?://[^\s<>]+", re.I),
    "code": re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{0,11}[-_]?[0-9][A-Z0-9]*"
                       r"(?:[-_][A-Z0-9]+)*(?![A-Za-z0-9])", re.I),
}


def _filter_hits(hits, *, request, slots, text_keywords: tuple[str, ...] = ()):
    entity = _ENTITIES.get(slots.entity_type)
    keywords = tuple(keyword.casefold() for keyword in text_keywords)
    out = []
    for row in hits:
        if row.single_chat or row.open_conversation_id != request.group:
            continue
        if _is_trigger(request, row.open_message_id, row.snippet):
            continue
        if slots.msg_type != "all" and slots.msg_type not in getattr(row, "msg_types", frozenset()):
            continue
        if entity and not entity.search(row.snippet):
            continue
        if keywords and not any(keyword in row.snippet.casefold() for keyword in keywords):
            continue
        out.append(row)
    return out


def _search_group_with_slots(
    *,
    principal,
    settings,
    access_token: str,
    request,
    slots: GroupSearchSlots,
    start_utc: datetime,
    end_utc: datetime,
    grant_is_current,
):
    group_id = request.group
    now_utc = datetime.now(timezone.utc)
    bounded_end = min(end_utc, now_utc)
    span_label = _format_span(start_utc, bounded_end)
    if start_utc >= bounded_end:
        return GroupMaterial(
            "no_match", (), searched_keywords=slots.keywords, span_label=span_label, sort_by=slots.sort_by,
        )

    scoped = {
        "principal": principal, "settings": settings, "access_token": access_token,
        "resolved_group_id": group_id, "end_utc": bounded_end, "grant_is_current": grant_is_current,
        "sender_name": slots.sender_name, "bot_user_ref": request.bot_user_ref,
        "focus_pattern": _ENTITIES.get(slots.entity_type),
    }

    def history(*, message_budget=None, text_keywords=()):
        hist_start = max(start_utc, bounded_end - timedelta(days=MAX_MESSAGE_HISTORY_DAYS))
        result = list_group_history_hits_mcp(
            **scoped, start_utc=hist_start, msg_type=slots.msg_type, page_budget=3, message_budget=message_budget,
        )
        return material_from_hits(result, text_keywords=text_keywords, truncated=hist_start > start_utc)

    def material_from_hits(result, *, text_keywords=(), truncated=False):
        if not grant_is_current() or result.status == "denied":
            return GroupMaterial("denied")
        if result.status not in ("ok", "partial", "no_match"):
            return GroupMaterial(result.status)
        matched = _filter_hits(result.hits, request=request, slots=slots, text_keywords=text_keywords)
        evidence = tuple(GroupEvidence(row.snippet, row.occurred_at, row.sender) for row in matched)
        status = "partial" if truncated or result.status == "partial" else ("ok" if evidence else "no_match")
        return GroupMaterial(status, evidence, span_label=span_label, sort_by="latest")

    if slots.mention_me:
        result = query_message_hits_mcp(**scoped, start_utc=start_utc, keyword=None, page_budget=3)
        return material_from_hits(result, text_keywords=slots.keywords)

    if not slots.keywords:
        return history(message_budget=30 if slots.entity_type != "none" else None)

    by_id = {}
    match_counts: dict[str, int] = {}
    partial = False
    for kw in slots.keywords:
        if not grant_is_current():
            return GroupMaterial("denied")
        res = query_message_hits_mcp(**scoped, keyword=kw, start_utc=start_utc, page_budget=2)
        if not grant_is_current() or res.status == "denied":
            return GroupMaterial("denied")
        if res.status == "unavailable":
            return GroupMaterial("unavailable")
        if res.status == "partial":
            partial = True
        for row in _filter_hits(res.hits, request=request, slots=slots):
            by_id.setdefault(row.open_message_id, row)
            match_counts[row.open_message_id] = match_counts.get(row.open_message_id, 0) + 1

    used_fallback = ""
    if not by_id and slots.fallback_keyword:
        if not grant_is_current():
            return GroupMaterial("denied")
        fb_res = query_message_hits_mcp(**scoped, keyword=slots.fallback_keyword, start_utc=start_utc, page_budget=2)
        if not grant_is_current() or fb_res.status == "denied":
            return GroupMaterial("denied")
        if fb_res.status == "unavailable":
            return GroupMaterial("unavailable")
        if fb_res.status == "partial":
            partial = True
        for row in _filter_hits(fb_res.hits, request=request, slots=slots):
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

    evidence = tuple(GroupEvidence(row.snippet, row.occurred_at, row.sender) for row in ordered)
    if not evidence:
        status = "partial" if partial else "no_match"
    else:
        status = "partial" if partial else "ok"
    return GroupMaterial(
        status,
        evidence,
        used_fallback=used_fallback,
        searched_keywords=slots.keywords,
        span_label=span_label,
        sort_by=slots.sort_by,
    )


def read_group_interaction(
    conn, oauth, settings, principal, request, *, private, slots: GroupSearchSlots | None = None,
):
    if request.action == "quote" and request.quote and (
        private or request.quote_group == request.group
    ):
        return GroupMaterial("ok", (GroupEvidence(request.quote),))
    if request.action == "quote" and (not request.message_id or (
        request.quote_group and request.quote_group != request.group
    )):
        return GroupMaterial("unconfirmed_quote")
    if not oauth or not settings or not settings.allows_group_messages(principal):
        return GroupMaterial("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return GroupMaterial("authorization_required")
    except AuthorizationUnavailable:
        return GroupMaterial("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    if request.action == "group_detail":
        detail = fetch_group_detail_mcp(
            principal=principal,
            settings=settings,
            access_token=token,
            conversation_id=request.group,
            grant_is_current=current,
        )
        if not current():
            return GroupMaterial("authorization_required")
        if detail.status == "denied":
            return GroupMaterial("denied")
        if detail.status == "unavailable" or detail.info is None:
            return GroupMaterial("unavailable")
        return GroupMaterial(detail.status, (), credential=ref, detail=detail)

    if request.action == "quote":
        result = fetch_messages_by_ids_mcp(
            principal=principal, settings=settings, access_token=token,
            message_ids=(request.message_id,), grant_is_current=current,
            expected_conversation_id=request.group,
        )
        evidence = tuple(GroupEvidence(row.content, row.occurred_at, row.sender) for row in result.messages
                         if row.open_conversation_id == request.group and row.open_message_id == request.message_id)
        status = result.status if evidence or result.status != "ok" else "unconfirmed_quote"
        if not current():
            return GroupMaterial("authorization_required")
        if status == "denied":
            return GroupMaterial("denied")
        return GroupMaterial(status, evidence, ref)

    if request.action in ("search", "bound_private"):
        effective_slots = slots
        if effective_slots is None:
            kw = request.question.strip()
            if not kw:
                return GroupMaterial("no_match")
            effective_slots = GroupSearchSlots(keywords=(kw,))
        if effective_slots.start_date is not None or effective_slots.end_date is not None:
            try:
                start_local, end_local = resolve_slot_window(effective_slots)
            except GroupDateWindowError:
                return GroupMaterial("invalid_date_window")
        elif request.start and request.end:
            start_local, end_local = datetime.fromisoformat(request.start), datetime.fromisoformat(request.end)
        else:
            start_local, end_local = this_week_window()
        if (start_local.utcoffset() is None or end_local.utcoffset() is None
                or not timedelta(0) < end_local - start_local <= timedelta(days=MAX_SEARCH_DAYS)):
            return GroupMaterial("no_match")
        material = _search_group_with_slots(
            principal=principal,
            settings=settings,
            access_token=token,
            request=request,
            slots=effective_slots,
            start_utc=start_local.astimezone(timezone.utc),
            end_utc=end_local.astimezone(timezone.utc),
            grant_is_current=current,
        )
        if not current():
            return GroupMaterial("authorization_required")
        if material.status == "denied":
            return GroupMaterial("denied")
        if material.status not in ("ok", "partial", "no_match"):
            return GroupMaterial(material.status)
        return GroupMaterial(
            material.status,
            material.evidence,
            credential=ref,
            used_fallback=material.used_fallback,
            searched_keywords=material.searched_keywords,
            span_label=material.span_label,
            sort_by=material.sort_by,
        )

    # action == "history"
    now = datetime.now(timezone.utc)
    if request.start and request.end:
        start, end = datetime.fromisoformat(request.start), datetime.fromisoformat(request.end)
    else:
        start, end = this_week_window(now)
    if (start.utcoffset() is None or end.utcoffset() is None
            or not timedelta(0) < end - start <= timedelta(days=MAX_MESSAGE_HISTORY_DAYS)):
        return GroupMaterial("no_match")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    scope = SearchScope(principal.tenant, principal.installation, "message", request.group)
    source = DwsGroupMessagesMcpSource(
        principal, settings, request.group, token, current, bot_user_ref=request.bot_user_ref,
    )
    result = retrieve(source, principal, SearchRequest(scope, DateRange(start, end, "Asia/Shanghai")),
                      page_budget=2)
    evidence = tuple(
        GroupEvidence(row.snippet, row.occurred_at, row.title)
        for row in result.items
        if row.scope == scope and not _is_trigger(request, row.resource_ref, row.snippet)
    )
    status = result.status
    if not current():
        return GroupMaterial("authorization_required")
    if status == "denied":
        return GroupMaterial("denied")
    if status not in ("ok", "partial", "no_match"):
        return GroupMaterial(status)
    return GroupMaterial(status, evidence, ref, span_label=_summary_span(request, start, end, now))
