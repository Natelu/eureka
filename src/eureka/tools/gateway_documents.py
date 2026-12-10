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
    MAX_SEARCHABLE_TEXT_CHARS,
    VALID_DOC_SCOPES,
    VALID_RECENT_MODES,
    DocKeywordMatch,
    DwsDocContentResult,
    DwsDocItem,
    DwsDocPermissionsResult,
    DwsDocVersionsResult,
    extract_doc_keyword_matches,
    is_dingtalk_doc_url,
    list_doc_nodes_dws_mcp,
    list_doc_permissions_dws_mcp,
    list_doc_versions_dws_mcp,
    list_recent_docs_dws_mcp,
    read_doc_content_dws_mcp,
    search_docs_dws_mcp,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, resolve_employee_union_id
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.retrieval import SearchRequest, SearchResult, SearchScope, retrieve

DOC_SEARCH_TOOL = "workplace.docs.search"
DOC_READ_TOOL = "workplace.docs.read"
DOC_LIST_NODES_TOOL = "workplace.docs.list_nodes"
DOC_VERSIONS_TOOL = "workplace.docs.list_versions"
DOC_PERMISSIONS_TOOL = "workplace.docs.list_permissions"

DocSearchStatus = Literal["ok", "no_match", "partial", "denied", "unavailable"]
DocReadStatus = Literal[
    "ok",
    "clarify",
    "no_match",
    "unsupported_type",
    "file_too_large",
    "empty_text",
    "not_found",
    "denied",
    "unavailable",
]


@dataclass(frozen=True)
class DocSearchOutcome:
    status: DocSearchStatus
    keyword: str = field(default="", repr=False)
    items: tuple[DwsDocItem, ...] = field(default=(), repr=False)
    recent_mode: str = ""


@dataclass(frozen=True)
class DocReadOutcome:
    status: DocReadStatus
    query: str = field(default="", repr=False)
    doc: DwsDocItem | None = field(default=None, repr=False)
    content: str = field(default="", repr=False)
    truncated: bool = False
    candidates: tuple[DwsDocItem, ...] = field(default=(), repr=False)
    content_keyword: str = field(default="", repr=False)
    keyword_matches: tuple[DocKeywordMatch, ...] = field(default=(), repr=False)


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
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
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
    recent_mode: str | None = None,
    dws_mcp,
    credential_ref,
) -> DocSearchOutcome:
    """C09 Tool Gateway: search visible DingTalk docs or list recently visited/edited docs via DWS Doc MCP."""
    cleaned_kw = keyword.strip() if isinstance(keyword, str) and keyword.strip() else ""
    if cleaned_kw and (len(cleaned_kw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_kw)):
        raise ValueError("invalid document search keyword")
    if recent_mode is not None and recent_mode not in VALID_RECENT_MODES:
        raise ValueError("invalid document recent_mode")

    use_recent = not cleaned_kw and not extensions
    effective_recent_mode = (recent_mode or "visited") if use_recent else ""

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocSearchOutcome("denied", cleaned_kw, recent_mode=effective_recent_mode)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DocSearchOutcome("denied", cleaned_kw, recent_mode=effective_recent_mode)
    except AuthorizationUnavailable:
        return DocSearchOutcome("unavailable", cleaned_kw, recent_mode=effective_recent_mode)
    if ref != credential_ref:
        return DocSearchOutcome("denied", cleaned_kw, recent_mode=effective_recent_mode)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    if use_recent:
        res = list_recent_docs_dws_mcp(
            principal=principal,
            settings=dws_mcp,
            access_token=token,
            grant_is_current=current,
            operate_mode=effective_recent_mode,
        )
    else:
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
        return DocSearchOutcome("denied", cleaned_kw, recent_mode=effective_recent_mode)
    if res.status == "unavailable":
        return DocSearchOutcome("unavailable", cleaned_kw, recent_mode=effective_recent_mode)
    return DocSearchOutcome(res.status, cleaned_kw, items=res.items, recent_mode=effective_recent_mode)


def read_my_doc(
    conn,
    oauth,
    lease,
    node_id: str,
    *,
    dws_mcp,
    credential_ref,
    max_chars: int = MAX_DOC_CONTENT_CHARS,
    scope: str = "full",
    max_depth: int | None = None,
    start_block_id: str | None = None,
    end_block_id: str | None = None,
    history_version: int | None = None,
) -> DwsDocContentResult:
    """C10 internal Tool Gateway: read full Markdown or scoped outline/section/range of one verified doc."""
    if scope not in VALID_DOC_SCOPES:
        raise ValueError("invalid document read scope")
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
        scope=scope,
        max_depth=max_depth,
        start_block_id=start_block_id,
        end_block_id=end_block_id,
        history_version=history_version,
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
    content_keyword: str | None = None,
    dws_mcp,
    credential_ref,
    max_chars: int = MAX_DOC_CONTENT_CHARS,
) -> DocReadOutcome:
    """Locate one doc by title/keyword (or direct DingTalk URL) and read its Markdown or keyword excerpts."""
    cleaned = query.strip() if isinstance(query, str) else ""
    direct_url = is_dingtalk_doc_url(cleaned)
    if not cleaned or not all(ch.isprintable() for ch in cleaned) or (not direct_url and len(cleaned) > MAX_DOC_KEYWORD):
        raise ValueError("invalid document read query")
    cleaned_ckw = content_keyword.strip() if isinstance(content_keyword, str) and content_keyword.strip() else ""
    if cleaned_ckw and (len(cleaned_ckw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_ckw)):
        raise ValueError("invalid document content_keyword")

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
    except AuthorizationUnavailable:
        return DocReadOutcome("unavailable", cleaned, content_keyword=cleaned_ckw)
    if ref != credential_ref:
        return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    target: DwsDocItem | None = None
    target_ref: str
    if direct_url:
        target_ref = cleaned
    else:
        search_res = search_docs_dws_mcp(
            principal=principal,
            settings=dws_mcp,
            access_token=token,
            grant_is_current=current,
            keyword=cleaned,
            page_budget=1,
        )
        if not current() or search_res.status == "denied":
            return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
        if search_res.status == "unavailable":
            return DocReadOutcome("unavailable", cleaned, content_keyword=cleaned_ckw)
        files = [item for item in search_res.items if item.node_type != "folder"]
        if not files:
            return DocReadOutcome("no_match", cleaned, content_keyword=cleaned_ckw)

        q_cf = cleaned.casefold()
        exact = [item for item in files if item.name.strip().casefold() == q_cf]
        matches = exact if len(exact) == 1 else files
        if len(matches) > 1:
            return DocReadOutcome("clarify", cleaned, candidates=tuple(matches), content_keyword=cleaned_ckw)

        target = matches[0]
        if not target.is_readable_markdown:
            return DocReadOutcome("unsupported_type", cleaned, doc=target, content_keyword=cleaned_ckw)
        target_ref = target.node_id

    fetch_budget = max(max_chars, MAX_SEARCHABLE_TEXT_CHARS) if cleaned_ckw else max_chars
    body = read_doc_content_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        node_id=target_ref,
        grant_is_current=current,
        max_chars=fetch_budget,
    )
    if not current() or body.status == "denied":
        return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)

    resolved_doc = (
        DwsDocItem(
            node_id=body.node_id or target.node_id,
            name=body.title or target.name,
            doc_url=body.doc_url or target.doc_url,
            extension=body.extension or target.extension,
            node_type=target.node_type,
            updated_at=target.updated_at,
        )
        if target is not None
        else (
            DwsDocItem(
                node_id=body.node_id,
                name=body.title or cleaned,
                doc_url=body.doc_url or (cleaned if direct_url else ""),
                extension=body.extension,
                node_type="folder" if body.extension == "folder" else "file",
            )
            if body.node_id or body.title
            else None
        )
    )
    if body.status == "ok":
        kw_matches = (
            extract_doc_keyword_matches(body.content, cleaned_ckw, pdf_pages=body.pdf_pages)
            if cleaned_ckw else ()
        )
        bounded_content = body.content[:max_chars].rstrip() if len(body.content) > max_chars else body.content
        return DocReadOutcome(
            "ok",
            cleaned,
            doc=resolved_doc,
            content=bounded_content,
            truncated=body.truncated if cleaned_ckw else (body.truncated or len(body.content) > max_chars),
            content_keyword=cleaned_ckw,
            keyword_matches=kw_matches,
        )
    return DocReadOutcome(body.status, cleaned, doc=resolved_doc, content_keyword=cleaned_ckw)


def list_my_doc_nodes(
    conn,
    oauth,
    lease,
    *,
    folder_id: str | None = None,
    workspace_id: str | None = None,
    dws_mcp,
    credential_ref,
) -> DocSearchOutcome:
    """Internal Tool Gateway (`list_nodes`): list direct children of a visible folder or workspace."""
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocSearchOutcome("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DocSearchOutcome("denied")
    except AuthorizationUnavailable:
        return DocSearchOutcome("unavailable")
    if ref != credential_ref:
        return DocSearchOutcome("denied")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    res = list_doc_nodes_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        grant_is_current=current,
        folder_id=folder_id,
        workspace_id=workspace_id,
    )
    if not current() or res.status == "denied":
        return DocSearchOutcome("denied")
    if res.status == "unavailable":
        return DocSearchOutcome("unavailable")
    return DocSearchOutcome(res.status, items=res.items)


def list_my_doc_versions(
    conn,
    oauth,
    lease,
    node_id: str,
    *,
    dws_mcp,
    credential_ref,
) -> DwsDocVersionsResult:
    """Internal Tool Gateway (`list_doc_versions`): inspect historical versions of one visible doc."""
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DwsDocVersionsResult("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DwsDocVersionsResult("denied")
    except AuthorizationUnavailable:
        return DwsDocVersionsResult("unavailable")
    if ref != credential_ref:
        return DwsDocVersionsResult("denied")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    res = list_doc_versions_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        node_id=node_id,
        grant_is_current=current,
    )
    if not current() or res.status == "denied":
        return DwsDocVersionsResult("denied")
    return res


def list_my_doc_permissions(
    conn,
    oauth,
    lease,
    node_id: str,
    *,
    role_filter: tuple[str, ...] | None = None,
    dws_mcp,
    credential_ref,
) -> DwsDocPermissionsResult:
    """Internal Tool Gateway (`list_permission`): inspect collaborator roles on one visible doc."""
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DwsDocPermissionsResult("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return DwsDocPermissionsResult("denied")
    except AuthorizationUnavailable:
        return DwsDocPermissionsResult("unavailable")
    if ref != credential_ref:
        return DwsDocPermissionsResult("denied")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    res = list_doc_permissions_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        node_id=node_id,
        grant_is_current=current,
        role_filter=role_filter,
    )
    if not current() or res.status == "denied":
        return DwsDocPermissionsResult("denied")
    return res
