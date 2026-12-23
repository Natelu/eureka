"""Read only the conversation bound by the trusted group event via GroupMessageService."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from eureka.integrations.dingtalk.dws_group_details import GroupDetailResult, fetch_group_detail_mcp
from eureka.integrations.dingtalk.dws_messages import (
    MAX_MESSAGE_HISTORY_DAYS,
    MAX_SEARCH_DAYS,
    fetch_messages_by_ids_mcp,
    list_group_history_hits_mcp,
    query_message_hits_mcp,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.group_intent import (
    SHANGHAI, GroupDateWindowError, GroupSearchSlots, resolve_slot_window, this_week_window,
)
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.tools.group_message_service import (
    GroupMessageEvidence,
    format_span_label,
    is_trigger_message,
    read_group_history_core,
    search_group_slots_core,
)

# Backward-compatible alias for existing group interaction callers and tests.
GroupEvidence = GroupMessageEvidence


@dataclass(frozen=True)
class GroupMaterial:
    status: str
    evidence: tuple[GroupMessageEvidence, ...] = ()
    credential: object = None
    used_fallback: str = field(default="", repr=False)
    searched_keywords: tuple[str, ...] = field(default=(), repr=False)
    span_label: str = ""
    sort_by: str = "relevance"
    detail: GroupDetailResult | None = field(default=None, repr=False)


def _summary_span(request, start: datetime, end: datetime, now: datetime) -> str:
    if request.last_24_hours and end - start == timedelta(hours=24):
        return "近 24 小时"
    if not (request.start and request.end):
        return "本周"
    span = format_span_label(start, end)
    today = now.astimezone(SHANGHAI).date()
    if span == today.isoformat():
        return "今日"
    if span == (today - timedelta(days=1)).isoformat():
        return "昨日"
    week_start, _ = this_week_window(now)
    if start == week_start and (end - timedelta(microseconds=1)).astimezone(SHANGHAI).date() == today:
        return "本周"
    return span


def _trigger_filter(request):
    return lambda message_id, snippet: is_trigger_message(
        message_id,
        snippet,
        question=request.question,
        trigger_message_id=request.trigger_message_id,
        trigger_open_message_id=request.trigger_open_message_id,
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
        evidence = tuple(
            GroupEvidence(row.content, row.occurred_at, row.sender, row.open_message_id)
            for row in result.messages
            if row.open_conversation_id == request.group and row.open_message_id == request.message_id
        )
        status = result.status if evidence or result.status != "ok" else "unconfirmed_quote"
        if not current():
            return GroupMaterial("authorization_required")
        if status == "denied":
            return GroupMaterial("denied")
        return GroupMaterial(status, evidence, ref)

    exclude_trigger = _trigger_filter(request)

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
        material = search_group_slots_core(
            principal=principal,
            settings=settings,
            access_token=token,
            group_id=request.group,
            slots=effective_slots,
            start_utc=start_local.astimezone(timezone.utc),
            end_utc=end_local.astimezone(timezone.utc),
            grant_is_current=current,
            bot_user_ref=request.bot_user_ref,
            exclude_trigger=exclude_trigger,
            query_hits_fn=query_message_hits_mcp,
            list_history_hits_fn=list_group_history_hits_mcp,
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
    history = read_group_history_core(
        principal,
        settings,
        token,
        grant_is_current=current,
        start_utc=start,
        end_utc=end,
        group_id=request.group,
        bot_user_ref=request.bot_user_ref,
        page_budget=2,
        exclude_trigger=exclude_trigger,
        span_label=_summary_span(request, start, end, now),
    )
    if not current():
        return GroupMaterial("authorization_required")
    if history.status == "denied":
        return GroupMaterial("denied")
    if history.status not in ("ok", "partial", "no_match"):
        return GroupMaterial(history.status)
    evidence = tuple(
        GroupEvidence(row.snippet, row.occurred_at, row.title, row.resource_ref)
        for row in history.messages
    )
    return GroupMaterial(history.status, evidence, ref, span_label=history.span_label)
