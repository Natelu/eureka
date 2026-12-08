"""Tool Gateway for authorized message history, keyword search and personal mentions."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource, GROUP_PAGE_BUDGET
from eureka.integrations.dingtalk.dws_messages import (
    DEFAULT_MENTION_DAYS,
    DEFAULT_SEARCH_DAYS,
    DwsGroupMessagesMcpSource,
    MAX_MESSAGE_HISTORY_DAYS,
    MAX_SEARCH_DAYS,
    MAX_SEARCH_KEYWORD,
    MAX_SENDER_CHARS,
    MAX_UNREAD_CHAT_COUNT,
    MESSAGE_PAGE_BUDGET,
    MessageSearchHit,
    UnreadConversation,
    list_unread_chats_mcp,
    query_message_hits_mcp,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.workplace.entities import Candidate, resolve_entities
from eureka.workplace.query import DateRange, parse_query
from eureka.workplace.retrieval import Evidence, SearchRequest, SearchScope, retrieve

GROUP_MESSAGES_TOOL = "workplace.groups.read_messages"
MESSAGE_SEARCH_TOOL = "workplace.messages.search"
MY_MENTIONS_TOOL = "workplace.messages.list_my_mentions"
UNREAD_CHATS_TOOL = "workplace.messages.list_unread_chats"
SHANGHAI = ZoneInfo("Asia/Shanghai")

GroupMessagesStatus = Literal[
    "ok",
    "no_match",
    "partial",
    "clarify_group",
    "group_partial",
    "group_not_found",
    "denied",
    "unavailable",
]


@dataclass(frozen=True)
class GroupMessagesOutcome:
    status: GroupMessagesStatus
    group_name: str = field(default="", repr=False)
    group_candidates: tuple[Candidate, ...] = field(default=(), repr=False)
    messages: tuple[Evidence, ...] = field(default=(), repr=False)
    date_range: tuple[date, date] | None = None


@dataclass(frozen=True)
class MessageSearchOutcome:
    status: GroupMessagesStatus
    keyword: str | None = field(default="", repr=False)
    group_name: str = field(default="", repr=False)
    sender_name: str = field(default="", repr=False)
    group_candidates: tuple[Candidate, ...] = field(default=(), repr=False)
    hits: tuple[MessageSearchHit, ...] = field(default=(), repr=False)
    date_range: tuple[date, date] | None = None


@dataclass(frozen=True)
class UnreadChatsOutcome:
    status: Literal["ok", "no_match", "denied", "unavailable"]
    conversations: tuple[UnreadConversation, ...] = field(default=(), repr=False)
    exclude_muted: bool = False


def read_group_messages(
    conn,
    oauth,
    lease,
    group_name: str,
    start_date: date,
    end_date: date,
    *,
    dws_mcp,
    credential_ref,
) -> GroupMessagesOutcome:
    """Resolve one visible internal group via C06 and retrieve bounded history via C07."""
    if (type(start_date) is not date or type(end_date) is not date
            or start_date > end_date or (end_date - start_date).days >= MAX_MESSAGE_HISTORY_DAYS):
        raise ValueError("expected a bounded group message date range")
    query = parse_query({"kind": "group", "name": group_name})
    span = (start_date, end_date)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_group_messages(principal):
        return GroupMessagesOutcome("denied", query.name, date_range=span)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return GroupMessagesOutcome("denied", query.name, date_range=span)
    except AuthorizationUnavailable:
        return GroupMessagesOutcome("unavailable", query.name, date_range=span)
    if ref != credential_ref:
        return GroupMessagesOutcome("denied", query.name, date_range=span)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    # 1. Resolve target group strictly within the requester's visible internal org groups.
    group_source = DwsGroupMcpSource(principal, dws_mcp, token, current)
    group_res = resolve_entities(group_source, principal, query, page_budget=GROUP_PAGE_BUDGET)
    if not current() or group_res.status == "denied":
        return GroupMessagesOutcome("denied", query.name, date_range=span)
    if group_res.status == "unavailable":
        return GroupMessagesOutcome("unavailable", query.name, date_range=span)
    if group_res.status == "no_match":
        return GroupMessagesOutcome("group_not_found", query.name, date_range=span)
    if group_res.status == "clarify":
        return GroupMessagesOutcome(
            "clarify_group", query.name, group_candidates=group_res.candidates, date_range=span,
        )
    if group_res.status == "partial":
        if not group_res.candidates:
            return GroupMessagesOutcome("group_not_found", query.name, date_range=span)
        return GroupMessagesOutcome(
            "group_partial", query.name, group_candidates=group_res.candidates, date_range=span,
        )
    if group_res.status != "resolved" or len(group_res.candidates) != 1:
        return GroupMessagesOutcome("unavailable", query.name, date_range=span)

    target = group_res.candidates[0]
    scope = SearchScope(principal.tenant, principal.installation, "message", target.ref)
    start_utc = datetime.combine(start_date, time.min, SHANGHAI).astimezone(timezone.utc)
    end_utc = datetime.combine(end_date + timedelta(days=1), time.min, SHANGHAI).astimezone(timezone.utc)
    dates = DateRange(start_utc, end_utc, SHANGHAI.key)

    # 2. Retrieve historical messages strictly bound to the resolved group & time interval.
    msg_source = DwsGroupMessagesMcpSource(principal, dws_mcp, target.ref, token, current)
    search_res = retrieve(msg_source, principal, SearchRequest(scope, dates), page_budget=MESSAGE_PAGE_BUDGET)
    if not current() or search_res.status == "denied":
        return GroupMessagesOutcome("denied", target.label, date_range=span)
    if search_res.status in ("unavailable", "unsupported"):
        return GroupMessagesOutcome("unavailable", target.label, date_range=span)

    ordered = sorted(
        search_res.items,
        key=lambda ev: (ev.occurred_at or datetime.min.replace(tzinfo=timezone.utc), ev.resource_ref),
    )
    return GroupMessagesOutcome(
        search_res.status,
        target.label,
        messages=tuple(ordered),
        date_range=span,
    )


def search_messages(
    conn,
    oauth,
    lease,
    keyword: str | None,
    *,
    group_name: str | None = None,
    sender_name: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    dws_mcp,
    credential_ref,
) -> MessageSearchOutcome:
    """Locate keyword matches or the requester's own mentions, optionally scoped to one visible group."""
    cleaned_kw = keyword
    if keyword is not None:
        cleaned_kw = keyword.strip() if isinstance(keyword, str) else ""
        if not cleaned_kw or len(cleaned_kw) > MAX_SEARCH_KEYWORD or not cleaned_kw.isprintable():
            raise ValueError("invalid message search keyword")

    cleaned_sender = sender_name.strip() if isinstance(sender_name, str) and sender_name.strip() else ""
    if cleaned_sender and (len(cleaned_sender) > MAX_SENDER_CHARS or not all(ch.isprintable() for ch in cleaned_sender)):
        raise ValueError("invalid message search sender_name")

    today = datetime.now(SHANGHAI).date()
    if start_date is None and end_date is None:
        end_day = today
        default_days = DEFAULT_MENTION_DAYS if cleaned_kw is None else DEFAULT_SEARCH_DAYS
        start_day = today - timedelta(days=default_days - 1)
    elif start_date is not None and end_date is not None:
        if type(start_date) is not date or type(end_date) is not date:
            raise ValueError("invalid message search date range")
        start_day, end_day = start_date, end_date
    else:
        day = start_date if start_date is not None else end_date
        if type(day) is not date:
            raise ValueError("invalid message search date")
        start_day, end_day = day, day

    if start_day > end_day or (end_day - start_day).days >= MAX_SEARCH_DAYS:
        raise ValueError("expected a bounded message search date range")
    span = (start_day, end_day)

    group_query = (
        parse_query({"kind": "group", "name": group_name})
        if isinstance(group_name, str) and group_name.strip()
        else None
    )
    raw_group_label = group_query.name if group_query is not None else ""

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_group_messages(principal):
        return MessageSearchOutcome("denied", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return MessageSearchOutcome("denied", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
    except AuthorizationUnavailable:
        return MessageSearchOutcome("unavailable", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
    if ref != credential_ref:
        return MessageSearchOutcome("denied", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    resolved_group_id: str | None = None
    resolved_group_label = ""
    if group_query is not None:
        group_source = DwsGroupMcpSource(principal, dws_mcp, token, current)
        group_res = resolve_entities(group_source, principal, group_query, page_budget=GROUP_PAGE_BUDGET)
        if not current() or group_res.status == "denied":
            return MessageSearchOutcome("denied", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
        if group_res.status == "unavailable":
            return MessageSearchOutcome("unavailable", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
        if group_res.status == "no_match":
            return MessageSearchOutcome("group_not_found", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
        if group_res.status == "clarify":
            return MessageSearchOutcome(
                "clarify_group", cleaned_kw, raw_group_label, cleaned_sender,
                group_candidates=group_res.candidates, date_range=span,
            )
        if group_res.status == "partial":
            if not group_res.candidates:
                return MessageSearchOutcome("group_not_found", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
            return MessageSearchOutcome(
                "group_partial", cleaned_kw, raw_group_label, cleaned_sender,
                group_candidates=group_res.candidates, date_range=span,
            )
        if group_res.status != "resolved" or len(group_res.candidates) != 1:
            return MessageSearchOutcome("unavailable", cleaned_kw, raw_group_label, cleaned_sender, date_range=span)
        resolved_group_id = group_res.candidates[0].ref
        resolved_group_label = group_res.candidates[0].label

    now_utc = datetime.now(timezone.utc)
    start_utc = datetime.combine(start_day, time.min, SHANGHAI).astimezone(timezone.utc)
    raw_end_utc = datetime.combine(end_day + timedelta(days=1), time.min, SHANGHAI).astimezone(timezone.utc)
    # DingTalk's search_messages_by_keyword silently returns empty when endTime is in the future.
    end_utc = min(raw_end_utc, now_utc)
    if start_utc >= end_utc:
        return MessageSearchOutcome(
            "no_match", cleaned_kw, resolved_group_label or raw_group_label, cleaned_sender, date_range=span,
        )
    res = query_message_hits_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        keyword=cleaned_kw,
        start_utc=start_utc,
        end_utc=end_utc,
        grant_is_current=current,
        resolved_group_id=resolved_group_id,
        sender_name=cleaned_sender or None,
        page_budget=MESSAGE_PAGE_BUDGET,
    )
    if not current() or res.status == "denied":
        return MessageSearchOutcome(
            "denied", cleaned_kw, resolved_group_label or raw_group_label, cleaned_sender, date_range=span,
        )
    if res.status == "unavailable":
        return MessageSearchOutcome(
            "unavailable", cleaned_kw, resolved_group_label or raw_group_label, cleaned_sender, date_range=span,
        )
    return MessageSearchOutcome(
        res.status, cleaned_kw, resolved_group_label or raw_group_label, cleaned_sender,
        hits=res.hits, date_range=span,
    )


def list_unread_chats(
    conn,
    oauth,
    lease,
    *,
    count: int | None = None,
    exclude_muted: bool = False,
    dws_mcp,
    credential_ref,
) -> UnreadChatsOutcome:
    """List the requester's conversations that currently have unread messages (read-only)."""
    if count is not None and (type(count) is not int or not 1 <= count <= MAX_UNREAD_CHAT_COUNT):
        raise ValueError("invalid unread chats count")
    if type(exclude_muted) is not bool:
        raise ValueError("invalid unread chats exclude_muted flag")

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_group_messages(principal):
        return UnreadChatsOutcome("denied", exclude_muted=exclude_muted)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return UnreadChatsOutcome("denied", exclude_muted=exclude_muted)
    except AuthorizationUnavailable:
        return UnreadChatsOutcome("unavailable", exclude_muted=exclude_muted)
    if ref != credential_ref:
        return UnreadChatsOutcome("denied", exclude_muted=exclude_muted)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    res = list_unread_chats_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        grant_is_current=current,
        count=count,
        exclude_muted=exclude_muted,
    )
    if not current() or res.status == "denied":
        return UnreadChatsOutcome("denied", exclude_muted=exclude_muted)
    if res.status == "unavailable":
        return UnreadChatsOutcome("unavailable", exclude_muted=exclude_muted)
    return UnreadChatsOutcome(res.status, conversations=res.conversations, exclude_muted=exclude_muted)
