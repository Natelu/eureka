"""Delegated document search (C09) and content reading (C10) with pre-send visibility rechecks."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
import json
import re
from typing import Literal
import unicodedata
from zoneinfo import ZoneInfo
from time import monotonic

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.identity.admission import actor_admitted
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.dws_docs import (
    DOC_PAGE_BUDGET,
    DOC_TYPE_LABELS,
    MAX_DOC_CONTENT_CHARS,
    MAX_DOC_KEYWORD,
    MAX_DOC_PAGE_SIZE,
    MAX_SEARCHABLE_TEXT_CHARS,
    READABLE_DOC_EXTENSIONS,
    VALID_DOC_SCOPES,
    VALID_RECENT_MODES,
    DocKeywordMatch,
    DwsDocContentResult,
    DwsDocItem,
    DwsDocPermissionsResult,
    DwsDocVersionsResult,
    _valid_node_id,
    extract_doc_keyword_matches,
    is_dingtalk_doc_url,
    list_doc_nodes_dws_mcp,
    list_doc_permissions_dws_mcp,
    list_doc_versions_dws_mcp,
    list_recent_docs_dws_mcp,
    read_doc_content_dws_mcp,
    search_docs_dws_mcp,
    verify_doc_principal,
)
from eureka.integrations.dingtalk.dws_mcp import DwsMcpClient, SERVER_DOCUMENT
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, resolve_employee_union_id
from eureka.tasks.batch_selection import MAX_BATCH_ITEMS, BatchOption, BatchSelectionSpec
from eureka.tasks.leases import _require_owner, profile_subject
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.retrieval import SearchRequest, SearchResult, SearchScope, retrieve

DOC_SEARCH_TOOL = "workplace.docs.search"
DOC_READ_TOOL = "workplace.docs.read"
DOC_LIST_NODES_TOOL = "workplace.docs.list_nodes"
DOC_VERSIONS_TOOL = "workplace.docs.list_versions"
DOC_PERMISSIONS_TOOL = "workplace.docs.list_permissions"

DOC_TITLE_PAGE_SIZE = MAX_DOC_PAGE_SIZE
DOC_TITLE_PAGE_BUDGET = 2
DOC_TITLE_EXTENSIONS = (DOC_TYPE_LABELS.keys() | READABLE_DOC_EXTENSIONS) - {"folder"}
DOC_TITLE_WRAPPERS = ("《》", "【】", "「」", "『』", "“”", "‘’", '""', "''")
SHANGHAI = ZoneInfo("Asia/Shanghai")
_DOC_TITLE_SEP_RE = re.compile(r"[\s_\-—–·/\\]+")
_NOISE_PREFIX_RE = re.compile(r"^(?:那份|那个|一份|最新(?:版)?|202\d年?)[\s_\-—–·]*", re.IGNORECASE)
_NOISE_SUFFIX_RE = re.compile(
    r"[\s_\-—–·]*(?:最终版|终版|最新版|最新|定稿|终稿|草稿|副本|备份|文档|文件|表格|v\d+(?:\.\d+)*|202\d年?)$",
    re.IGNORECASE,
)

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


def _doc_title_loose_key(title: str) -> str:
    # Fold common word separators (-, _, —, ·, /, whitespace) while preserving '.' in versions.
    return _DOC_TITLE_SEP_RE.sub("", title.casefold())


def _fallback_title_query(title_query: str) -> str | None:
    """Derive one denoised fallback search keyword when the exact user phrase returns 0 hits."""
    trimmed = title_query.strip()
    candidate = trimmed
    for _ in range(3):
        updated = _NOISE_PREFIX_RE.sub("", candidate).strip()
        updated = _NOISE_SUFFIX_RE.sub("", updated).strip()
        if updated == candidate:
            break
        candidate = updated
    if candidate and candidate.casefold() != trimmed.casefold() and len(candidate) >= 2:
        return candidate
    tokens = [tok for tok in _DOC_TITLE_SEP_RE.split(trimmed) if len(tok) >= 2]
    if len(tokens) > 1:
        best = max(tokens, key=len)
        if best.casefold() != trimmed.casefold():
            return best
    return None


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
    loose_query = _doc_title_loose_key(query)
    terms = [term for term in _DOC_TITLE_SEP_RE.split(query.casefold()) if term]
    contained: list[tuple[float, DwsDocItem]] = []
    for item, title in candidates:
        loose_title = _doc_title_loose_key(title)
        if (query_key in title
                or (loose_query and loose_query in loose_title)
                or (len(terms) > 1 and all(term in title or term in loose_title for term in terms))):
            score = min(1.0, len(loose_query or query_key) / max(len(loose_title or title), 1))
            contained.append((score, item))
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


def _format_doc_option_label(item: DwsDocItem) -> str:
    clean_name = " ".join("".join(ch if ch.isprintable() else " " for ch in item.name).split())
    if len(clean_name) > 48:
        clean_name = clean_name[:47].rstrip() + "…"
    meta: list[str] = []
    if item.type_label:
        meta.append(item.type_label)
    if isinstance(item.updated_at, datetime):
        meta.append(item.updated_at.astimezone(SHANGHAI).strftime("%Y-%m-%d"))
    suffix = f"（{' · '.join(meta)}）" if meta else ""
    return f"{clean_name}{suffix}"


def build_doc_selection_spec(outcome: DocReadOutcome) -> BatchSelectionSpec:
    """Build a native interactive form card spec so the user can pick a candidate doc by node_id."""
    if outcome.status != "clarify" or not outcome.candidates:
        raise ValueError("doc selection spec requires clarify candidates")
    query = (outcome.query or "").strip()
    content_kw = (outcome.content_keyword or "").strip()
    if content_kw:
        short_kw = content_kw if len(content_kw) <= 16 else content_kw[:15] + "…"
        title = f"选择要检索「{short_kw}」的文档"
    else:
        title = "选择要读取的文档"

    if outcome.clarify_reason == "multiple_titles":
        desc = f"找到多篇标题与「{query}」相同的可见文档，请勾选目标文档并提交。"
    elif outcome.clarify_reason == "body_only_fallback":
        desc = f"找到与「{query}」相关的候选文档，请勾选要读取的文档并提交。"
    else:
        desc = f"找到与「{query}」标题相近的可见文档，请勾选要读取的文档并提交。"
    if outcome.search_incomplete:
        desc += "（目前仅查看了部分搜索结果。）"
    shown = outcome.candidates[:MAX_BATCH_ITEMS]
    if len(outcome.candidates) > MAX_BATCH_ITEMS:
        desc += f"（仅展示前 {MAX_BATCH_ITEMS} 篇。）"

    raw_labels = [_format_doc_option_label(item) for item in shown]
    label_counts = Counter(raw_labels)
    seen_labels: Counter[str] = Counter()
    options: list[BatchOption] = []
    for idx, (item, base_label) in enumerate(zip(shown, raw_labels), start=1):
        label = base_label
        if label_counts[base_label] > 1:
            seen_labels[base_label] += 1
            label = f"{base_label} #{seen_labels[base_label]}"
        payload = json.dumps({
            "node_id": item.node_id,
            "query": query or item.name,
            "name": item.name,
            "content_keyword": content_kw,
        }, ensure_ascii=False, separators=(",", ":"))
        options.append(BatchOption(index=f"opt_{idx}", label=label, request_json=payload))

    return BatchSelectionSpec(
        kind="doc_read",
        title=title,
        description=desc,
        field_label="请选择目标文档（建议勾选 1 篇）",
        items=tuple(options),
        default_all=False,
    )


def parse_doc_selection_payload(raw: str) -> dict[str, str]:
    """Validate an encrypted doc_read option payload before reading via Tool Gateway."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid doc selection payload")
    node_id = _valid_node_id(data.get("node_id"))
    if node_id is None:
        raise ValueError("invalid doc selection node_id")
    query = data.get("query")
    name = data.get("name")
    content_keyword = data.get("content_keyword") or ""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("invalid doc selection query")
    if name is not None and not isinstance(name, str):
        raise ValueError("invalid doc selection name")
    if not isinstance(content_keyword, str):
        raise ValueError("invalid doc selection content_keyword")
    return {
        "node_id": node_id,
        "query": query.strip(),
        "name": (name or query).strip(),
        "content_keyword": content_keyword.strip(),
    }


@dataclass(frozen=True)
class DocumentContent:
    status: str
    markdown: str = field(default="", repr=False)


def read_document_content(conn, oauth, principal, item, *, pilot, dws_mcp, expected_ref, deadline):
    scope = SearchScope(*principal.scope[:2], "document", pilot.workspace)
    if (item.scope != scope or expected_ref is None or not actor_admitted(principal.actor, pilot.actor)
            or principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or (getattr(pilot, "allowed_nodes", None) is not None and item.resource_ref not in pilot.allowed_nodes)
            or dws_mcp is None or not dws_mcp.allows(principal) or not dws_mcp.document_url):
        return DocumentContent("denied")
    if monotonic() >= deadline:
        return DocumentContent("unavailable")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return DocumentContent("denied")
    except AuthorizationUnavailable:
        return DocumentContent("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    if not recheck_document_reply(conn, oauth, principal, scope, ref, (item,)):
        return DocumentContent("unavailable" if current() else "denied")
    client = DwsMcpClient(dws_mcp, deadline=deadline)
    admission = client.check_cli_admission(token)
    if admission == "denied" or not current():
        return DocumentContent("denied")
    if admission != "allowed":
        return DocumentContent("unavailable")
    identity = client.verify_self_identity(principal, token)
    if identity == "denied" or not current():
        return DocumentContent("denied")
    if identity != "verified":
        return DocumentContent("unavailable")
    status, payloads = client.call_tool(
        SERVER_DOCUMENT, "get_document_content", {"nodeId": item.resource_ref, "format": "markdown"},
        token, request_id=2,
    )
    if not current() or status == "denied":
        return DocumentContent("denied")
    if status != "ok" or not payloads:
        return DocumentContent("unavailable")
    bodies = [payload for payload in payloads if "markdown" in payload]
    if len(bodies) != 1:
        return DocumentContent("unavailable")
    body, = bodies
    if not isinstance(body["markdown"], str) or any(
        payload.get("nodeId", item.resource_ref) != item.resource_ref
        or payload.get("workspaceId", scope.container_ref) != scope.container_ref
        for payload in payloads
    ):
        return DocumentContent("unavailable")
    incomplete = any(payload.get("hasMore") is True or payload.get("complete") is False for payload in payloads)
    status = "partial" if incomplete else "ok"
    return DocumentContent(status, body["markdown"])


def search_document_pilot(conn, oauth, principal, keyword, *, admitted, pilot_actor, workspace,
                          expected_ref, allowed_nodes=None):
    """Search a workspace selected by trusted pilot configuration using only the employee's grant."""
    if (admitted is not True or expected_ref is None
            or principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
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
        if ref != expected_ref:
            return SearchResult("denied")
        operator = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return SearchResult("denied")
    except AuthorizationUnavailable:
        return SearchResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    scope = SearchScope(*principal.scope[:2], "document", workspace)
    source = WorkspaceDocumentSource(principal, scope, operator, token, current, allowed_nodes=allowed_nodes)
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


def _doc_read_subject(conn, lease, *, allow_doc_batch: bool) -> str:
    try:
        return profile_subject(conn, lease)
    except PermissionError:
        if not allow_doc_batch:
            raise
        actor, _, kind, command = _require_owner(conn, lease)
        if kind != "private" or command != "calendar_batch":
            raise PermissionError("doc read requires an admitted private task") from None
        bound = conn.execute("""
            SELECT 1 FROM batch_selections
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
              AND actor_ref=%s AND kind='doc_read' AND status='RUNNING'
        """, (*lease.key, actor)).fetchone()
        if bound is None:
            raise PermissionError("doc read batch lease mismatch") from None
        return actor


def read_my_doc_by_query(
    conn,
    oauth,
    lease,
    query: str,
    *,
    node_id: str | None = None,
    content_keyword: str | None = None,
    dws_mcp,
    credential_ref,
    max_chars: int = MAX_DOC_CONTENT_CHARS,
) -> DocReadOutcome:
    """Locate one doc by title/keyword, direct DingTalk URL, or explicit node_id and read its content."""
    cleaned = _unwrap_doc_title(query.strip()) if isinstance(query, str) else ""
    direct_node_id = _valid_node_id(node_id) if node_id is not None else None
    if node_id is not None and direct_node_id is None:
        raise ValueError("invalid document node_id")
    direct_url = False if direct_node_id is not None else is_dingtalk_doc_url(cleaned)
    if not cleaned or not all(ch.isprintable() for ch in cleaned) or (
        direct_node_id is None and not direct_url and len(cleaned) > MAX_DOC_KEYWORD
    ):
        raise ValueError("invalid document read query")
    cleaned_ckw = content_keyword.strip() if isinstance(content_keyword, str) and content_keyword.strip() else ""
    if cleaned_ckw and (len(cleaned_ckw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_ckw)):
        raise ValueError("invalid document content_keyword")

    with conn.transaction():
        principal = Principal(
            lease.tenant, lease.installation,
            _doc_read_subject(conn, lease, allow_doc_batch=(direct_node_id is not None)),
        )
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

    mcp_client = DwsMcpClient(dws_mcp)
    verified = verify_doc_principal(mcp_client, principal, token, current)
    if verified != "ok":
        return DocReadOutcome(verified, cleaned, content_keyword=cleaned_ckw)

    target: DwsDocItem | None = None
    target_ref: str
    known_doc: DwsDocItem | None = None
    if direct_node_id is not None:
        target_ref = direct_node_id
    elif direct_url:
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
            page_size=DOC_TITLE_PAGE_SIZE,
            page_budget=DOC_TITLE_PAGE_BUDGET,
            stop_when=lambda items: sum(
                1 for _, title in _title_candidates(items, extension) if title == title_key
            ) >= 2,
            client=mcp_client,
            principal_verified=True,
        )
        if not current() or search_res.status == "denied":
            return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
        if search_res.status == "unavailable":
            return DocReadOutcome("unavailable", cleaned, content_keyword=cleaned_ckw)
        candidates = _title_candidates(search_res.items, extension)
        incomplete = search_res.status == "partial"

        if not candidates:
            if incomplete:
                return DocReadOutcome("partial", cleaned, content_keyword=cleaned_ckw)
            # 0-hit fallback 1: retry once with a denoised shorter keyword (always clarify, never auto-open).
            fallback_kw = _fallback_title_query(title_query)
            if fallback_kw:
                fb_res = search_docs_dws_mcp(
                    principal=principal,
                    settings=dws_mcp,
                    access_token=token,
                    grant_is_current=current,
                    keyword=fallback_kw,
                    page_size=DOC_TITLE_PAGE_SIZE,
                    page_budget=1,
                    client=mcp_client,
                    principal_verified=True,
                )
                if not current() or fb_res.status == "denied":
                    return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
                if fb_res.status in ("ok", "partial"):
                    fb_candidates = _title_candidates(fb_res.items, extension)
                    if fb_candidates:
                        fb_reason, fb_matches = _weak_title_candidates(title_query, fb_candidates)
                        if fb_reason == "body_only_fallback":
                            fb_reason, fb_matches = _weak_title_candidates(fallback_kw, fb_candidates)
                        return DocReadOutcome(
                            "clarify", cleaned, candidates=fb_matches, content_keyword=cleaned_ckw,
                            clarify_reason=fb_reason, search_incomplete=(fb_res.status == "partial"),
                        )
            # 0-hit fallback 2: inspect recently visited docs for close title matches only.
            recent_res = list_recent_docs_dws_mcp(
                principal=principal,
                settings=dws_mcp,
                access_token=token,
                grant_is_current=current,
                operate_mode="visited",
                max_results=20,
                page_budget=1,
                client=mcp_client,
                principal_verified=True,
            )
            if not current() or recent_res.status == "denied":
                return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw)
            if recent_res.status in ("ok", "partial"):
                recent_candidates = _title_candidates(recent_res.items, extension)
                if recent_candidates:
                    rec_reason, rec_matches = _weak_title_candidates(title_query, recent_candidates)
                    if rec_reason == "body_only_fallback" and fallback_kw:
                        rec_reason, rec_matches = _weak_title_candidates(fallback_kw, recent_candidates)
                    if rec_reason in ("title_contains", "title_fuzzy"):
                        return DocReadOutcome(
                            "clarify", cleaned, candidates=rec_matches, content_keyword=cleaned_ckw,
                            clarify_reason=rec_reason, search_incomplete=False,
                        )
            return DocReadOutcome("no_match", cleaned, content_keyword=cleaned_ckw)

        exact = [item for item, title in candidates if title == title_key]
        if len(exact) == 1:
            target = exact[0]
        elif len(exact) > 1:
            return DocReadOutcome(
                "clarify", cleaned, candidates=_rank_titles([(1.0, item) for item in exact]),
                content_keyword=cleaned_ckw, clarify_reason="multiple_titles", search_incomplete=incomplete,
            )
        else:
            reason, matches = _weak_title_candidates(title_query, candidates)
            if reason == "title_contains" and len(matches) == 1 and not incomplete:
                target = matches[0]
            else:
                return DocReadOutcome(
                    "clarify", cleaned, candidates=matches, content_keyword=cleaned_ckw,
                    clarify_reason=reason, search_incomplete=incomplete,
                )

        if not target.is_readable_markdown:
            return DocReadOutcome("unsupported_type", cleaned, doc=target, content_keyword=cleaned_ckw)
        target_ref = target.node_id
        known_doc = target

    fetch_budget = max(max_chars, MAX_SEARCHABLE_TEXT_CHARS) if cleaned_ckw else max_chars
    body = read_doc_content_dws_mcp(
        principal=principal,
        settings=dws_mcp,
        access_token=token,
        node_id=target_ref,
        grant_is_current=current,
        max_chars=fetch_budget,
        client=mcp_client,
        principal_verified=True,
        known_doc=known_doc,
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
