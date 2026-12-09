"""Read only the conversation bound by the trusted group event."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource,
    fetch_messages_by_ids_mcp,
    query_message_hits_mcp,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import SearchRequest, SearchScope, retrieve


@dataclass(frozen=True)
class GroupEvidence:
    content: str = field(repr=False)
    time: datetime | None = None


@dataclass(frozen=True)
class GroupMaterial:
    status: str
    evidence: tuple[GroupEvidence, ...] = ()
    credential: object = None


def read_group_interaction(conn, oauth, settings, principal, request, *, private):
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
        return GroupMaterial("denied")
    except AuthorizationUnavailable:
        return GroupMaterial("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    if request.action == "quote":
        result = fetch_messages_by_ids_mcp(
            principal=principal, settings=settings, access_token=token,
            message_ids=(request.message_id,), grant_is_current=current,
            expected_conversation_id=request.group,
        )
        evidence = tuple(GroupEvidence(row.content, row.occurred_at) for row in result.messages
                         if row.open_conversation_id == request.group and row.open_message_id == request.message_id)
        status = result.status if evidence or result.status != "ok" else "unconfirmed_quote"
    else:
        start, end = datetime.fromisoformat(request.start), datetime.fromisoformat(request.end)
        if start.utcoffset() is None or end.utcoffset() is None or not timedelta(0) < end-start <= timedelta(days=1):
            return GroupMaterial("no_match")
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        if request.action == "search":
            result = query_message_hits_mcp(
                principal=principal, settings=settings, access_token=token, keyword=request.question,
                start_utc=start, end_utc=end, grant_is_current=current, resolved_group_id=request.group,
                page_budget=2,
            )
            evidence = tuple(GroupEvidence(row.snippet, row.occurred_at) for row in result.hits
                             if not row.single_chat and row.open_conversation_id == request.group)
        else:
            scope = SearchScope(principal.tenant, principal.installation, "message", request.group)
            source = DwsGroupMessagesMcpSource(principal, settings, request.group, token, current)
            result = retrieve(source, principal, SearchRequest(scope, DateRange(start, end, "Asia/Shanghai")),
                              page_budget=2)
            evidence = tuple(GroupEvidence(row.snippet, row.occurred_at) for row in result.items
                             if row.scope == scope)
        status = result.status
    if not current() or status == "denied":
        return GroupMaterial("denied")
    if status not in ("ok", "partial", "no_match"):
        return GroupMaterial(status)
    return GroupMaterial(status, evidence, ref)
