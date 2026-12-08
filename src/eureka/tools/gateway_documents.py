"""Delegated document search (C09) and content reading (C10) with pre-send visibility rechecks."""
from dataclasses import dataclass, field
from typing import Literal

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.dws_docs import (
    DOC_PAGE_BUDGET,
    MAX_DOC_CONTENT_CHARS,
    MAX_DOC_KEYWORD,
    DwsDocContentResult,
    DwsDocItem,
    read_doc_content_dws_mcp,
    search_docs_dws_mcp,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, resolve_employee_union_id
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.retrieval import SearchRequest, SearchResult, SearchScope, retrieve

DOC_SEARCH_TOOL = "workplace.docs.search"
DOC_READ_TOOL = "workplace.docs.read"

DocSearchStatus = Literal["ok", "no_match", "partial", "denied", "unavailable"]
DocReadStatus = Literal["ok", "clarify", "no_match", "unsupported_type", "not_found", "denied", "unavailable"]


@dataclass(frozen=True)
class DocSearchOutcome:
    status: DocSearchStatus
    keyword: str = field(default="", repr=False)
    items: tuple[DwsDocItem, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class DocReadOutcome:
    status: DocReadStatus
    query: str = field(default="", repr=False)
    doc: DwsDocItem | None = field(default=None, repr=False)
    content: str = field(default="", repr=False)
    truncated: bool = False
    candidates: tuple[DwsDocItem, ...] = field(default=(), repr=False)


def search_document_pilot(conn, oauth, principal, keyword, *, admitted, pilot_actor, workspace):
    """Search a workspace selected by trusted pilot configuration using only the employee's grant."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if admitted is not True or not pilot_actor or principal != expected:
        return SearchResult("denied")
    if (not isinstance(workspace, str) or not workspace.strip() or workspace.strip() != workspace
            or not isinstance(keyword, str) or not keyword.strip()
            or not keyword.isprintable() or len(keyword.encode()) > 256):
        raise ValueError("invalid document pilot scope or keyword")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("document pilot requires its own transactions")
    resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        operator = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return SearchResult("denied")
    except AuthorizationUnavailable:
        return SearchResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    scope = SearchScope(*principal.scope[:2], "document", workspace)
    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    return retrieve(source, principal, SearchRequest(scope, keyword=keyword.strip()), page_budget=1, visibility_budget=4)


def recheck_document_reply(conn, oauth, principal, scope, expected_ref, items):
    """Verify node visibility again using the original employee's current grant."""
    if oauth is None or expected_ref is None or not 1 <= len(items) <= 4:
        return ()
    resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if ref != expected_ref:
            return ()
        operator = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
    except (PermissionError, AuthorizationUnavailable):
        return ()

    def current():
        return oauth.cipher.credential_is_current(conn, principal, ref)

    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    visible = tuple(item for item in items if source.visible(principal, item) is True)
    return visible if current() else ()


def search_my_docs(
    conn,
    oauth,
    lease,
    keyword: str | None = None,
    *,
    extensions: tuple[str, ...] | None = None,
    dws_mcp,
    credential_ref,
) -> DocSearchOutcome:
    """C09 Tool Gateway: search the current employee's visible DingTalk documents via DWS Doc MCP."""
    cleaned_kw = keyword.strip() if isinstance(keyword, str) and keyword.strip() else ""
    if cleaned_kw and (len(cleaned_kw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_kw)):
        raise ValueError("invalid document search keyword")

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocSearchOutcome("denied", cleaned_kw)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DocSearchOutcome("denied", cleaned_kw)
    except AuthorizationUnavailable:
        return DocSearchOutcome("unavailable", cleaned_kw)
    if ref != credential_ref:
        return DocSearchOutcome("denied", cleaned_kw)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    res = search_docs_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        grant_is_current=current,
        keyword=cleaned_kw or None,
        extensions=extensions,
        page_budget=DOC_PAGE_BUDGET,
    )
    if not current() or res.status == "denied":
        return DocSearchOutcome("denied", cleaned_kw)
    if res.status == "unavailable":
        return DocSearchOutcome("unavailable", cleaned_kw)
    return DocSearchOutcome(res.status, cleaned_kw, items=res.items)


def read_my_doc(
    conn,
    oauth,
    lease,
    node_id: str,
    *,
    dws_mcp,
    credential_ref,
    max_chars: int = MAX_DOC_CONTENT_CHARS,
) -> DwsDocContentResult:
    """C10 Tool Gateway: read bounded Markdown content of one verified nodeId under the requester's grant."""
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DwsDocContentResult("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DwsDocContentResult("denied")
    except AuthorizationUnavailable:
        return DwsDocContentResult("unavailable")
    if ref != credential_ref:
        return DwsDocContentResult("denied")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    res = read_doc_content_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        node_id=node_id,
        grant_is_current=current,
        max_chars=max_chars,
    )
    if not current() or res.status == "denied":
        return DwsDocContentResult("denied")
    return res


def read_my_doc_by_query(
    conn,
    oauth,
    lease,
    query: str,
    *,
    dws_mcp,
    credential_ref,
    max_chars: int = MAX_DOC_CONTENT_CHARS,
) -> DocReadOutcome:
    """Locate one document by title/keyword via C09 and read its Markdown body via C10 (clarify if ambiguous)."""
    cleaned = query.strip() if isinstance(query, str) else ""
    if not cleaned or len(cleaned) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned):
        raise ValueError("invalid document read query")

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocReadOutcome("denied", cleaned)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DocReadOutcome("denied", cleaned)
    except AuthorizationUnavailable:
        return DocReadOutcome("unavailable", cleaned)
    if ref != credential_ref:
        return DocReadOutcome("denied", cleaned)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    search_res = search_docs_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        grant_is_current=current,
        keyword=cleaned,
        page_budget=1,
    )
    if not current() or search_res.status == "denied":
        return DocReadOutcome("denied", cleaned)
    if search_res.status == "unavailable":
        return DocReadOutcome("unavailable", cleaned)
    files = [item for item in search_res.items if item.node_type != "folder"]
    if not files:
        return DocReadOutcome("no_match", cleaned)

    q_cf = cleaned.casefold()
    exact = [item for item in files if item.name.strip().casefold() == q_cf]
    matches = exact if len(exact) == 1 else files
    if len(matches) > 1:
        return DocReadOutcome("clarify", cleaned, candidates=tuple(matches))

    target = matches[0]
    if not target.is_readable_markdown:
        return DocReadOutcome("unsupported_type", cleaned, doc=target)

    body = read_doc_content_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        node_id=target.node_id,
        grant_is_current=current,
        max_chars=max_chars,
    )
    if not current() or body.status == "denied":
        return DocReadOutcome("denied", cleaned)
    if body.status == "ok":
        return DocReadOutcome("ok", cleaned, doc=target, content=body.content, truncated=body.truncated)
    return DocReadOutcome(body.status, cleaned, doc=target)
