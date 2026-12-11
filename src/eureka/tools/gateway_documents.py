"""Delegated document search (C09) and content reading (C10) with pre-send visibility rechecks."""
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Literal
import unicodedata

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.dws_docs import (
    DOC_PAGE_BUDGET,
    DOC_TYPE_LABELS,
    MAX_DOC_CONTENT_CHARS,
    MAX_DOC_KEYWORD,
    MAX_SEARCHABLE_TEXT_CHARS,
    READABLE_DOC_EXTENSIONS,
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

DOC_TITLE_PAGE_BUDGET = 2
DOC_TITLE_EXTENSIONS = (DOC_TYPE_LABELS.keys() | READABLE_DOC_EXTENSIONS) - {"folder"}
DOC_TITLE_WRAPPERS = ("《》", "【】", "「」", "『』", "“”", "‘’", '""', "''")

DocSearchStatus = Literal["ok", "no_match", "partial", "denied", "unavailable"]
DocReadStatus = Literal[
    "ok",
    "clarify",
    "partial",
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
    clarify_reason: Literal["multiple_titles", "title_contains", "title_fuzzy", "body_only_fallback"] | None = None
    search_incomplete: bool = False
    search_truncated: bool = False


def _unwrap_doc_title(title: str) -> str:
    if len(title) > 2 and title[0] + title[-1] in DOC_TITLE_WRAPPERS:
        return title[1:-1].strip()
    return title


def _doc_title_parts(title: str) -> tuple[str, str]:
    normalized = _unwrap_doc_title(unicodedata.normalize("NFKC", title).strip())
    base, _, suffix = normalized.rpartition(".")
    if base.strip() and suffix.casefold() in DOC_TITLE_EXTENSIONS:
        return base.strip(), suffix.casefold()
    return normalized, ""


def _doc_title_key(title: str) -> str:
    # Keep punctuation in the title, including the decimal point in version numbers.
    return "".join(title.casefold().split())


def _title_candidates(
    items: tuple[DwsDocItem, ...], extension: str,
) -> list[tuple[DwsDocItem, str]]:
    candidates = []
    for item in items:
        if item.node_type == "folder":
            continue
        title, name_extension = _doc_title_parts(item.name)
        if extension and (item.extension or name_extension).casefold() != extension:
            continue
        candidates.append((item, _doc_title_key(title)))
    return candidates


def _rank_titles(scored: list[tuple[float, DwsDocItem]]) -> tuple[DwsDocItem, ...]:
    return tuple(item for _, item in sorted(scored, key=lambda match: (
        match[0],
        match[1].is_readable_markdown,
        match[1].updated_at.timestamp() if match[1].updated_at else float("-inf"),
    ), reverse=True))


def _weak_title_candidates(query: str, candidates: list[tuple[DwsDocItem, str]]):
    query_key = _doc_title_key(query)
    terms = query.casefold().split()
    contained = [
        (len(query_key) / len(title), item)
        for item, title in candidates
        if query_key in title or (len(terms) > 1 and all(term in title for term in terms))
    ]
    if contained:
        return "title_contains", _rank_titles(contained)

    fuzzy = []
    if len(query_key) >= 3:
        query_counts = Counter(query_key)
        for item, title in candidates:
            overlap = sum((query_counts & Counter(title)).values()) / len(query_key)
            similarity = SequenceMatcher(None, query_key, title, autojunk=False).ratio()
            score = 0.55 * overlap + 0.45 * similarity
            if score >= 0.55:
                fuzzy.append((score, item))
    if fuzzy:
        return "title_fuzzy", _rank_titles(fuzzy)
    return "body_only_fallback", _rank_titles([(0.0, item) for item, _ in candidates])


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
    cleaned = _unwrap_doc_title(query.strip()) if isinstance(query, str) else ""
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
        title_query, extension = _doc_title_parts(cleaned)
        title_key = _doc_title_key(title_query)
        if not title_key:
            raise ValueError("invalid document title")
        search_res = search_docs_dws_mcp(
            principal=principal,
            settings=dws_mcp,
            access_token=token,
            grant_is_current=current,
            keyword=title_query if len(title_query) <= MAX_DOC_KEYWORD else cleaned,
            page_budget=DOC_TITLE_PAGE_BUDGET,
            stop_when=lambda items: any(
                title == title_key for _, title in _title_candidates(items, extension)
            ),
        )
        if not current() or search_res.status == "denied":
            return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
        if search_res.status == "unavailable":
            return DocReadOutcome("unavailable", cleaned, content_keyword=cleaned_ckw)
        candidates = _title_candidates(search_res.items, extension)
        incomplete = search_res.status == "partial"
        if not candidates:
            status = "partial" if incomplete else "no_match"
            return DocReadOutcome(status, cleaned, content_keyword=cleaned_ckw)

        exact = [item for item, title in candidates if title == title_key]
        if len(exact) != 1:
            if exact:
                reason, matches = "multiple_titles", _rank_titles([(1.0, item) for item in exact])
            else:
                reason, matches = _weak_title_candidates(title_query, candidates)
            return DocReadOutcome(
                "clarify", cleaned, candidates=matches, content_keyword=cleaned_ckw,
                clarify_reason=reason, search_incomplete=incomplete,
            )

        target = exact[0]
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
            extract_doc_keyword_matches(
                body.content, cleaned_ckw, pdf_pages=body.pdf_pages, office_sections=body.office_sections,
            )
            if cleaned_ckw else ()
        )
        bounded_content = body.content[:max_chars].rstrip() if len(body.content) > max_chars else body.content
        return DocReadOutcome(
            "ok",
            cleaned,
            doc=resolved_doc,
            content=bounded_content,
            truncated=body.truncated or len(body.content) > max_chars,
            content_keyword=cleaned_ckw,
            keyword_matches=kw_matches,
            search_truncated=bool(cleaned_ckw) and body.truncated,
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
