"""C07 Tool Gateway: resolve an authorized internal group and read bounded historical messages."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource, GROUP_PAGE_BUDGET
from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource, MAX_MESSAGE_HISTORY_DAYS, MESSAGE_PAGE_BUDGET,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.workplace.entities import Candidate, resolve_entities
from eureka.workplace.query import DateRange, parse_query
from eureka.workplace.retrieval import Evidence, SearchRequest, SearchScope, retrieve

GROUP_MESSAGES_TOOL = "workplace.groups.read_messages"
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
