"""Search internal groups and read group details/members using the task's delegated grant."""
from dataclasses import dataclass, field
from typing import Literal

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_group_details import (
    GroupInfo, GroupMember, fetch_group_detail_mcp,
)
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource, GROUP_PAGE_BUDGET
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.workplace.entities import Candidate, Resolution, resolve_entities
from eureka.workplace.query import parse_query

GROUP_SEARCH_TOOL = "workplace.groups.search"
GROUP_DETAIL_TOOL = "workplace.groups.read_detail"

GroupDetailStatus = Literal[
    "ok",
    "partial",
    "clarify_group",
    "group_partial",
    "group_not_found",
    "denied",
    "unavailable",
]


@dataclass(frozen=True)
class GroupDetailOutcome:
    status: GroupDetailStatus
    group_name: str = field(default="", repr=False)
    info: GroupInfo | None = field(default=None, repr=False)
    members: tuple[GroupMember, ...] = field(default=(), repr=False)
    members_complete: bool = True
    group_candidates: tuple[Candidate, ...] = field(default=(), repr=False)


def search_visible_groups(conn, oauth, lease, name: str, *, dws_mcp, credential_ref) -> Resolution:
    query = parse_query({"kind": "group", "name": name})
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_group_search(principal):
        return Resolution("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return Resolution("denied")
    except AuthorizationUnavailable:
        return Resolution("unavailable")
    if ref != credential_ref:
        return Resolution("denied")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsGroupMcpSource(principal, dws_mcp, token, current)
    result = resolve_entities(source, principal, query, page_budget=GROUP_PAGE_BUDGET)
    return result if current() else Resolution("denied")


def read_group_detail(
    conn,
    oauth,
    lease,
    *,
    group_name: str | None = None,
    conversation_id: str | None = None,
    dws_mcp,
    credential_ref,
) -> GroupDetailOutcome:
    """Resolve a visible internal group (or use a server-trusted conversation_id) and read its info & members."""
    if (group_name is None) == (conversation_id is None):
        raise ValueError("expected exactly one of group_name or conversation_id")
    query = parse_query({"kind": "group", "name": group_name}) if group_name is not None else None
    raw_label = query.name if query is not None else ""

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_group_messages(principal):
        return GroupDetailOutcome("denied", raw_label)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return GroupDetailOutcome("denied", raw_label)
    except AuthorizationUnavailable:
        return GroupDetailOutcome("unavailable", raw_label)
    if ref != credential_ref:
        return GroupDetailOutcome("denied", raw_label)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    target_cid = conversation_id
    target_label = raw_label
    if query is not None:
        group_source = DwsGroupMcpSource(principal, dws_mcp, token, current)
        group_res = resolve_entities(group_source, principal, query, page_budget=GROUP_PAGE_BUDGET)
        if not current() or group_res.status == "denied":
            return GroupDetailOutcome("denied", raw_label)
        if group_res.status == "unavailable":
            return GroupDetailOutcome("unavailable", raw_label)
        if group_res.status == "no_match":
            return GroupDetailOutcome("group_not_found", raw_label)
        if group_res.status == "clarify":
            return GroupDetailOutcome("clarify_group", raw_label, group_candidates=group_res.candidates)
        if group_res.status == "partial":
            if not group_res.candidates:
                return GroupDetailOutcome("group_not_found", raw_label)
            return GroupDetailOutcome("group_partial", raw_label, group_candidates=group_res.candidates)
        if group_res.status != "resolved" or len(group_res.candidates) != 1:
            return GroupDetailOutcome("unavailable", raw_label)
        target_cid = group_res.candidates[0].ref
        target_label = group_res.candidates[0].label

    detail = fetch_group_detail_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        conversation_id=target_cid,
        grant_is_current=current,
    )
    if not current() or detail.status == "denied":
        return GroupDetailOutcome("denied", target_label)
    if detail.status == "unavailable" or detail.info is None:
        return GroupDetailOutcome("unavailable", target_label)
    return GroupDetailOutcome(
        detail.status,
        detail.info.title or target_label,
        info=detail.info,
        members=detail.members,
        members_complete=detail.members_complete,
    )
