"""Delegated document search (C09) and content reading (C10) with pre-send visibility rechecks."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
import json
import re
from time import monotonic
from typing import Literal
import unicodedata
from zoneinfo import ZoneInfo

from eureka.identity.authorization import Principal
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
from eureka.integrations.dingtalk.dws_mcp import DwsMcpClient
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.batch_selection import MAX_BATCH_ITEMS, BatchOption, BatchSelectionSpec
from eureka.tasks.leases import _require_owner, profile_subject, renew
from eureka.tools.gateway_delegated import resolve_active_delegated_token

DOC_SEARCH_TOOL = "workplace.docs.search"
DOC_READ_TOOL = "workplace.docs.read"
DOC_LIST_NODES_TOOL = "workplace.docs.list_nodes"
DOC_VERSIONS_TOOL = "workplace.docs.list_versions"
DOC_PERMISSIONS_TOOL = "workplace.docs.list_permissions"

DOC_TITLE_PAGE_SIZE = MAX_DOC_PAGE_SIZE
DOC_TITLE_PAGE_BUDGET = 2
DOC_TITLE_EXTENSIONS = (DOC_TYPE_LABELS.keys() | READABLE_DOC_EXTENSIONS) - {"folder", "cofolder"}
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
    folder: str = field(default="", repr=False)
    folder_issue: str = ""
    unchecked: int = 0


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
    failure_stage: str = ""
    summarize: bool = False
    summary_focus: str = field(default="", repr=False)
    summary: object | None = field(default=None, repr=False)
    summary_failed: bool = False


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
        if item.is_folder:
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
    want_summary = bool(getattr(outcome, "summarize", False))
    summary_focus = (getattr(outcome, "summary_focus", "") or "").strip()
    if content_kw:
        short_kw = content_kw if len(content_kw) <= 16 else content_kw[:15] + "…"
        title = f"选择要检索「{short_kw}」的文档"
    elif want_summary:
        title = "选择要总结的文档"
    else:
        title = "选择要读取的文档"

    action_verb = "总结" if want_summary else "读取"
    if outcome.clarify_reason == "multiple_titles":
        desc = f"找到多篇标题与「{query}」相同的可见文档，请勾选目标文档并提交。"
    elif outcome.clarify_reason == "body_only_fallback":
        desc = f"找到与「{query}」相关的候选文档，请勾选要{action_verb}的文档并提交。"
    else:
        desc = f"找到与「{query}」标题相近的可见文档，请勾选要{action_verb}的文档并提交。"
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
        option_data = {
            "node_id": item.node_id,
            "query": query or item.name,
            "name": item.name,
            "content_keyword": content_kw,
        }
        if want_summary:
            option_data["summarize"] = True
            if summary_focus:
                option_data["summary_focus"] = summary_focus
        payload = json.dumps(option_data, ensure_ascii=False, separators=(",", ":"))
        options.append(BatchOption(index=f"opt_{idx}", label=label, request_json=payload))

    return BatchSelectionSpec(
        kind="doc_read",
        title=title,
        description=desc,
        field_label="请选择目标文档（建议勾选 1 篇）",
        items=tuple(options),
        default_all=False,
    )


def parse_doc_selection_payload(raw: str) -> dict[str, object]:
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
    summarize = data.get("summarize", False)
    summary_focus = data.get("summary_focus") or ""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("invalid doc selection query")
    if name is not None and not isinstance(name, str):
        raise ValueError("invalid doc selection name")
    if not isinstance(content_keyword, str):
        raise ValueError("invalid doc selection content_keyword")
    if type(summarize) is not bool:
        raise ValueError("invalid doc selection summarize flag")
    if not isinstance(summary_focus, str) or len(summary_focus.strip()) > 120:
        raise ValueError("invalid doc selection summary_focus")
    result: dict[str, object] = {
        "node_id": node_id,
        "query": query.strip(),
        "name": (name or query).strip(),
        "content_keyword": content_keyword.strip(),
    }
    if summarize:
        result["summarize"] = True
        if summary_focus.strip():
            result["summary_focus"] = summary_focus.strip()
    return result


def search_my_docs(
    conn,
    oauth,
    lease,
    keyword: str | None = None,
    *,
    extensions: tuple[str, ...] | None = None,
    recent_mode: str | None = None,
    folder: str | None = None,
    dws_mcp,
    credential_ref,
) -> DocSearchOutcome:
    """C09 Tool Gateway: search visible DingTalk docs or list recently visited/edited docs via DWS Doc MCP."""
    cleaned_kw = keyword.strip() if isinstance(keyword, str) and keyword.strip() else ""
    if cleaned_kw and (len(cleaned_kw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_kw)):
        raise ValueError("invalid document search keyword")
    if recent_mode is not None and recent_mode not in VALID_RECENT_MODES:
        raise ValueError("invalid document recent_mode")

    if folder is not None:
        if (recent_mode or not isinstance(folder, str) or not folder.strip() or not folder.isprintable()
                or (len(folder.strip()) > MAX_DOC_KEYWORD and not is_dingtalk_doc_url(folder.strip()))):
            raise ValueError("invalid folder scope")
        return _search_folder(conn, oauth, lease, folder.strip(), cleaned_kw, extensions,
                              dws_mcp=dws_mcp, credential_ref=credential_ref)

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

    mcp_client = DwsMcpClient(dws_mcp)
    verified = verify_doc_principal(mcp_client, principal, token, current)
    if verified != "ok":
        return DocSearchOutcome(verified, cleaned_kw, recent_mode=effective_recent_mode)

    if use_recent:
        res = list_recent_docs_dws_mcp(
            principal=principal,
            settings=dws_mcp,
            access_token=token,
            grant_is_current=current,
            operate_mode=effective_recent_mode,
            client=mcp_client,
            principal_verified=True,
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
            client=mcp_client,
            principal_verified=True,
        )
        # Fallback 1: generic Chinese "文档" is often over-narrowed to ['adoc'], hiding PDF/Word/PPT matches.
        if (cleaned_kw and res.status == "no_match" and extensions
                and {ext.casefold() for ext in extensions} == {"adoc"} and current()):
            res = search_docs_dws_mcp(
                principal=principal,
                settings=dws_mcp,
                access_token=token,
                grant_is_current=current,
                keyword=cleaned_kw,
                extensions=None,
                page_budget=DOC_PAGE_BUDGET,
                client=mcp_client,
                principal_verified=True,
            )
            extensions = None
        # Fallback 2: search_documents may miss uploaded/recent PDFs or files not yet full-text indexed;
        # inspect recently visited/edited docs for close title matches only (never surface unrelated docs).
        if cleaned_kw and res.status == "no_match" and current():
            ext_filter = {ext.casefold() for ext in extensions} if extensions else set()
            fallback_kw = _fallback_title_query(cleaned_kw)
            for mode in ("visited", "edited"):
                if not current():
                    return DocSearchOutcome("denied", cleaned_kw, recent_mode=effective_recent_mode)
                recent_res = list_recent_docs_dws_mcp(
                    principal=principal,
                    settings=dws_mcp,
                    access_token=token,
                    grant_is_current=current,
                    operate_mode=mode,
                    max_results=20,
                    page_budget=1,
                    client=mcp_client,
                    principal_verified=True,
                )
                if not current() or recent_res.status == "denied":
                    return DocSearchOutcome("denied", cleaned_kw, recent_mode=effective_recent_mode)
                if recent_res.status not in ("ok", "partial") or not recent_res.items:
                    continue
                filtered_items = tuple(
                    item for item in recent_res.items
                    if not ext_filter or (item.extension or _doc_title_parts(item.name)[1]).casefold() in ext_filter
                )
                recent_candidates = _title_candidates(filtered_items, "")
                if not recent_candidates:
                    continue
                rec_reason, rec_matches = _weak_title_candidates(cleaned_kw, recent_candidates)
                if rec_reason == "body_only_fallback" and fallback_kw:
                    rec_reason, rec_matches = _weak_title_candidates(fallback_kw, recent_candidates)
                if rec_reason in ("title_contains", "title_fuzzy"):
                    return DocSearchOutcome("ok", cleaned_kw, items=rec_matches, recent_mode=effective_recent_mode)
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
    summarize: bool = False,
    summary_focus: str | None = None,
    summarizer=None,
    on_progress=None,
    dws_mcp,
    credential_ref,
    max_chars: int = MAX_DOC_CONTENT_CHARS,
) -> DocReadOutcome:
    """Locate one doc by title/keyword, direct DingTalk URL, or explicit node_id and read/summarize its content."""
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
    cleaned_focus = (
        " ".join(summary_focus.strip().split())
        if isinstance(summary_focus, str) and summary_focus.strip() else ""
    )
    if cleaned_focus and (len(cleaned_focus) > 120 or not all(ch.isprintable() for ch in cleaned_focus)):
        raise ValueError("invalid document summary_focus")
    want_summary = bool(summarize) and not cleaned_ckw

    with conn.transaction():
        principal = Principal(
            lease.tenant, lease.installation,
            _doc_read_subject(conn, lease, allow_doc_batch=(direct_node_id is not None)),
        )
    if oauth is None or dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw,
                              summarize=want_summary, summary_focus=cleaned_focus)
    if want_summary and not dws_mcp.allows_doc_summary(principal):
        want_summary = False
        cleaned_focus = ""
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
                            summarize=want_summary, summary_focus=cleaned_focus,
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
                            summarize=want_summary, summary_focus=cleaned_focus,
                        )
            return DocReadOutcome("no_match", cleaned, content_keyword=cleaned_ckw)

        exact = [item for item, title in candidates if title == title_key]
        if len(exact) == 1:
            target = exact[0]
        elif len(exact) > 1:
            return DocReadOutcome(
                "clarify", cleaned, candidates=_rank_titles([(1.0, item) for item in exact]),
                content_keyword=cleaned_ckw, clarify_reason="multiple_titles", search_incomplete=incomplete,
                summarize=want_summary, summary_focus=cleaned_focus,
            )
        else:
            reason, matches = _weak_title_candidates(title_query, candidates)
            if reason == "title_contains" and len(matches) == 1 and not incomplete:
                target = matches[0]
            else:
                return DocReadOutcome(
                    "clarify", cleaned, candidates=matches, content_keyword=cleaned_ckw,
                    clarify_reason=reason, search_incomplete=incomplete,
                    summarize=want_summary, summary_focus=cleaned_focus,
                )

        if not target.is_readable_markdown:
            return DocReadOutcome("unsupported_type", cleaned, doc=target, content_keyword=cleaned_ckw)
        target_ref = target.node_id
        known_doc = target

    summary_input_budget = max_chars
    if want_summary and summarizer is not None:
        from eureka.agent.doc_summary import MAX_DOC_SUMMARY_INPUT_CHARS
        summary_input_budget = max(max_chars, MAX_DOC_SUMMARY_INPUT_CHARS)
        if on_progress is not None:
            if cleaned_focus:
                on_progress(f"正在读取并解析文档内容（关注点：{cleaned_focus}）…")
            else:
                on_progress("正在读取并解析文档内容…")
    fetch_budget = max(max_chars, MAX_SEARCHABLE_TEXT_CHARS) if cleaned_ckw else summary_input_budget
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
        return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw,
                              summarize=want_summary, summary_focus=cleaned_focus)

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
        summary_result = None
        summary_failed = False
        if want_summary and summarizer is not None and body.content.strip():
            from eureka.agent.doc_summary import DocumentSummaryDenied, DocumentSummaryFailed

            doc_title = resolved_doc.name if resolved_doc is not None else cleaned
            doc_type = resolved_doc.type_label if resolved_doc is not None else "文档"

            def renew_lease():
                if not hasattr(lease, "token"):
                    return
                try:
                    with conn.transaction():
                        renew(conn, lease, seconds=120)
                except PermissionError:
                    raise DocumentSummaryDenied("job lease expired") from None

            try:
                summary_result = summarizer.summarize(
                    title=doc_title,
                    doc_type=doc_type,
                    content=body.content,
                    focus=cleaned_focus,
                    truncated_by_source=body.truncated,
                    pdf_pages=body.pdf_pages,
                    office_sections=body.office_sections,
                    grant_is_current=current,
                    on_progress=on_progress,
                    on_heartbeat=renew_lease,
                )
            except DocumentSummaryDenied:
                return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw,
                                      summarize=want_summary, summary_focus=cleaned_focus)
            except DocumentSummaryFailed:
                summary_failed = True
                try:
                    renew_lease()
                except DocumentSummaryDenied:
                    return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw,
                                          summarize=want_summary, summary_focus=cleaned_focus)
            if not current():
                return DocReadOutcome("denied", cleaned, content_keyword=cleaned_ckw,
                                      summarize=want_summary, summary_focus=cleaned_focus)
        return DocReadOutcome(
            "ok",
            cleaned,
            doc=resolved_doc,
            content=bounded_content,
            truncated=body.truncated or len(body.content) > max_chars,
            content_keyword=cleaned_ckw,
            keyword_matches=kw_matches,
            search_truncated=bool(cleaned_ckw) and body.truncated,
            summarize=want_summary,
            summary_focus=cleaned_focus,
            summary=summary_result,
            summary_failed=summary_failed,
        )
    return DocReadOutcome(body.status, cleaned, doc=resolved_doc, content_keyword=cleaned_ckw,
                          failure_stage=body.failure_stage, summarize=want_summary, summary_focus=cleaned_focus)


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


_FOLDER_READ_LIMIT = 5
_FOLDER_READ_SECONDS = 20


def _search_folder(conn, oauth, lease, folder, keyword, extensions, *, dws_mcp, credential_ref):
    """Resolve the container first. Never use global keyword matches as folder results."""
    scope = dict(dws_mcp=dws_mcp, credential_ref=credential_ref)
    if is_dingtalk_doc_url(folder):
        folder_id = folder
        label = "指定文件夹"
    else:
        found = search_my_docs(conn, oauth, lease, folder, **scope)
        if found.status in ("denied", "unavailable"):
            return DocSearchOutcome(found.status, folder=folder)
        candidates = {item.node_id: item for item in found.items
                      if item.is_folder and item.name.strip() == folder and item.node_id}
        if found.status == "partial" or len(candidates) != 1:
            reason = "incomplete" if found.status == "partial" else "ambiguous" if candidates else "missing"
            return DocSearchOutcome("partial", keyword, folder=folder, folder_issue=reason)
        folder_id = next(iter(candidates))
        label = folder

    listing = list_my_doc_nodes(conn, oauth, lease, folder_id=folder_id, **scope)
    if listing.status in ("denied", "unavailable"):
        return DocSearchOutcome(listing.status, folder=label)
    matches = []
    unchecked = reads = 0
    deadline = monotonic() + _FOLDER_READ_SECONDS
    for item in listing.items:
        if item.is_folder and (keyword or extensions):
            continue
        if extensions and (item.extension or _doc_title_parts(item.name)[1]).casefold() not in extensions:
            continue
        if not keyword or keyword.casefold() in item.name.casefold():
            matches.append(item)
            continue
        if (not item.is_readable_markdown or not _valid_node_id(item.node_id)
                or reads >= _FOLDER_READ_LIMIT or monotonic() >= deadline):
            unchecked += 1
            continue
        reads += 1
        # Keep the original credential pinned on every child read, including after revocation.
        result = read_my_doc_by_query(conn, oauth, lease, "文件夹内文档", node_id=item.node_id,
                                      content_keyword=keyword, **scope)
        if result.status == "denied":
            return DocSearchOutcome("denied")
        if result.status == "ok" and result.keyword_matches:
            matches.append(item)
        elif result.status not in ("ok", "empty_text") or result.search_truncated:
            unchecked += 1
    partial = listing.status == "partial" or unchecked > 0
    status = "partial" if partial else "ok" if matches else "no_match"
    return DocSearchOutcome(status, keyword, tuple(matches), folder=label, unchecked=unchecked)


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
