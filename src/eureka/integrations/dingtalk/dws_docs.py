"""C09 document search and C10 document content reading over employee-scoped DWS Doc MCP."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient,
    DwsMcpSettings,
    SERVER_DOC,
)

MCP_TOOL_SEARCH_DOCS = "search_documents"
MCP_TOOL_DOC_INFO = "get_document_info"
MCP_TOOL_DOC_CONTENT = "get_document_content"
DOC_PAGE_SIZE = 10
DOC_PAGE_BUDGET = 3
MAX_DOC_KEYWORD = 64
MAX_DOC_TITLE_CHARS = 120
MAX_DOC_CONTENT_CHARS = 8000
READABLE_DOC_EXTENSIONS = frozenset({"adoc"})

DOC_TYPE_LABELS = {
    "adoc": "在线文档",
    "able": "多维表",
    "axls": "在线表格",
    "amind": "脑图",
    "aboard": "白板",
    "folder": "文件夹",
    "pdf": "PDF",
    "docx": "Word",
    "doc": "Word",
    "xlsx": "Excel",
    "xls": "Excel",
    "pptx": "PPT",
    "ppt": "PPT",
    "md": "Markdown",
    "txt": "文本",
}


def _clean_single_line(value: str, *, max_len: int) -> str:
    collapsed = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def _clean_markdown(value: str, *, max_chars: int) -> tuple[str, bool]:
    cleaned = "".join(ch for ch in value if ch.isprintable() or ch in ("\n", "\t")).strip()
    if len(cleaned) <= max_chars:
        return cleaned, False
    return cleaned[:max_chars].rstrip(), True


def _safe_dingtalk_doc_url(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    candidate = raw.strip()
    if not candidate or len(candidate) > 512 or any(ch.isspace() or not ch.isprintable() for ch in candidate):
        return ""
    parts = urlsplit(candidate)
    host = (parts.hostname or "").lower()
    if (parts.scheme != "https" or not host
            or not (host == "dingtalk.com" or host.endswith(".dingtalk.com"))
            or parts.username is not None or parts.password is not None):
        return ""
    return candidate


def _parse_ms_timestamp(raw: object) -> datetime | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        seconds = raw / 1000.0 if raw > 10_000_000_000 else float(raw)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _valid_node_id(raw: object) -> str | None:
    if (not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 128
            or any(ch.isspace() or not ch.isprintable() for ch in raw.strip())):
        return None
    return raw.strip()


@dataclass(frozen=True)
class DwsDocItem:
    node_id: str
    name: str
    doc_url: str = ""
    extension: str = ""
    node_type: str = "file"
    updated_at: datetime | None = None

    @property
    def type_label(self) -> str:
        ext = (self.extension or "").lower()
        if ext in DOC_TYPE_LABELS:
            return DOC_TYPE_LABELS[ext]
        if self.node_type == "folder":
            return "文件夹"
        return ext.upper() if ext else "文档"

    @property
    def is_readable_markdown(self) -> bool:
        return self.node_type != "folder" and (self.extension or "").lower() in READABLE_DOC_EXTENSIONS


@dataclass(frozen=True)
class DwsDocSearchResult:
    status: str  # "ok", "no_match", "partial", "denied", "unavailable"
    items: tuple[DwsDocItem, ...] = ()


@dataclass(frozen=True)
class DwsDocContentResult:
    status: str  # "ok", "unsupported_type", "not_found", "denied", "unavailable"
    node_id: str = ""
    title: str = ""
    doc_url: str = ""
    extension: str = ""
    content: str = ""
    truncated: bool = False


def _verify_principal(
    client: DwsMcpClient,
    principal: Principal,
    access_token: str,
    grant_is_current: Callable[[], bool],
) -> str:
    """Verify CLI org admission and self identity under an active delegated grant."""
    if grant_is_current() is not True:
        return "denied"
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return "denied" if admission == "denied" else "unavailable"
    if grant_is_current() is not True:
        return "denied"
    identity = client.verify_self_identity(principal, access_token)
    if identity != "verified":
        return "denied" if identity == "denied" else "unavailable"
    if grant_is_current() is not True:
        return "denied"
    return "ok"


def _parse_doc_search_page(payloads) -> tuple[str, list[DwsDocItem], bool, str | None]:
    pages = [part for part in (payloads or ()) if isinstance(part.get("documents"), list)]
    if not pages:
        return "unavailable", [], False, None
    page = pages[-1]
    rows = page["documents"]
    if len(rows) > 50:
        return "unavailable", [], False, None

    items: list[DwsDocItem] = []
    for row in rows:
        if not isinstance(row, dict):
            return "unavailable", [], False, None
        node_id = _valid_node_id(row.get("nodeId"))
        if node_id is None:
            return "unavailable", [], False, None
        raw_name = row.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        ext_raw = row.get("extension")
        extension = ext_raw.strip().lower() if isinstance(ext_raw, str) and ext_raw.strip() else ""
        ntype_raw = row.get("nodeType")
        node_type = ntype_raw.strip().lower() if isinstance(ntype_raw, str) and ntype_raw.strip() else "file"
        ts = (
            _parse_ms_timestamp(row.get("lastEditTime"))
            or _parse_ms_timestamp(row.get("updateTime"))
            or _parse_ms_timestamp(row.get("createTime"))
        )
        items.append(DwsDocItem(
            node_id=node_id,
            name=_clean_single_line(raw_name, max_len=MAX_DOC_TITLE_CHARS),
            doc_url=_safe_dingtalk_doc_url(row.get("docUrl")),
            extension=extension,
            node_type=node_type,
            updated_at=ts,
        ))

    has_more = page.get("hasMore")
    if not isinstance(has_more, bool):
        return "ok", items, True, None
    raw_next = page.get("nextPageToken")
    next_token = raw_next.strip() if isinstance(raw_next, str) and raw_next.strip() else None
    return "ok", items, has_more, next_token


def search_docs_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    grant_is_current: Callable[[], bool],
    keyword: str | None = None,
    extensions: tuple[str, ...] | None = None,
    page_budget: int = DOC_PAGE_BUDGET,
) -> DwsDocSearchResult:
    """C09 document search over employee-scoped DWS Doc MCP (`search_documents`)."""
    cleaned_kw = keyword.strip() if isinstance(keyword, str) and keyword.strip() else None
    if cleaned_kw is not None and (
        len(cleaned_kw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_kw)
    ):
        return DwsDocSearchResult("unavailable")
    if page_budget < 1:
        return DwsDocSearchResult("unavailable")
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocSearchResult("denied")

    client = DwsMcpClient(settings)
    verified = _verify_principal(client, principal, access_token, grant_is_current)
    if verified != "ok":
        return DwsDocSearchResult(verified)

    seen_ids: set[str] = set()
    seen_tokens: set[str] = set()
    collected: list[DwsDocItem] = []
    page_token: str | None = None
    complete = False

    for page_num in range(page_budget):
        if grant_is_current() is not True:
            return DwsDocSearchResult("denied")
        arguments: dict[str, object] = {"pageSize": DOC_PAGE_SIZE}
        if cleaned_kw is not None:
            arguments["keyword"] = cleaned_kw
        if extensions:
            arguments["extensions"] = list(extensions)
        if page_token is not None:
            arguments["pageToken"] = page_token

        call_status, payloads = client.call_tool(
            SERVER_DOC,
            MCP_TOOL_SEARCH_DOCS,
            arguments,
            access_token,
            request_id=2 + page_num,
        )
        if grant_is_current() is not True:
            return DwsDocSearchResult("denied")
        if call_status != "ok":
            if call_status == "denied":
                return DwsDocSearchResult("denied")
            if collected:
                complete = False
                break
            return DwsDocSearchResult("unavailable")

        parse_status, page_items, has_more, next_token = _parse_doc_search_page(payloads)
        if parse_status != "ok":
            return DwsDocSearchResult("unavailable")

        added = 0
        for item in page_items:
            if item.node_id not in seen_ids:
                seen_ids.add(item.node_id)
                collected.append(item)
                added += 1

        if not has_more:
            complete = True
            break
        if not next_token or next_token in seen_tokens or added == 0:
            complete = False
            break
        seen_tokens.add(next_token)
        page_token = next_token

    if grant_is_current() is not True:
        return DwsDocSearchResult("denied")
    if not collected:
        return DwsDocSearchResult("no_match" if complete else "partial")
    return DwsDocSearchResult("ok" if complete else "partial", tuple(collected))


def read_doc_content_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    node_id: str,
    grant_is_current: Callable[[], bool],
    max_chars: int = MAX_DOC_CONTENT_CHARS,
) -> DwsDocContentResult:
    """C10 document content reader over employee-scoped DWS Doc MCP (`get_document_info` + `get_document_content`)."""
    clean_id = _valid_node_id(node_id)
    if clean_id is None or max_chars < 1:
        return DwsDocContentResult("unavailable")
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocContentResult("denied")

    client = DwsMcpClient(settings)
    verified = _verify_principal(client, principal, access_token, grant_is_current)
    if verified != "ok":
        return DwsDocContentResult(verified)

    # 1. Check metadata first so non-adoc files & folders report unsupported_type honestly.
    info_status, info_payloads = client.call_tool(
        SERVER_DOC,
        MCP_TOOL_DOC_INFO,
        {"nodeId": clean_id},
        access_token,
        request_id=2,
    )
    if grant_is_current() is not True:
        return DwsDocContentResult("denied")
    if info_status != "ok":
        return DwsDocContentResult("denied" if info_status == "denied" else "unavailable", node_id=clean_id)

    info_obj = next(
        (part for part in (info_payloads or ()) if isinstance(part.get("nodeId"), str)),
        None,
    )
    if not isinstance(info_obj, dict) or _valid_node_id(info_obj.get("nodeId")) != clean_id:
        return DwsDocContentResult("not_found", node_id=clean_id)

    info_title = (
        _clean_single_line(info_obj["name"], max_len=MAX_DOC_TITLE_CHARS)
        if isinstance(info_obj.get("name"), str) and info_obj["name"].strip()
        else ""
    )
    info_url = _safe_dingtalk_doc_url(info_obj.get("docUrl"))
    info_ext = info_obj.get("extension").strip().lower() if isinstance(info_obj.get("extension"), str) else ""
    info_ntype = info_obj.get("nodeType").strip().lower() if isinstance(info_obj.get("nodeType"), str) else "file"

    if info_ntype == "folder" or (info_ext and info_ext not in READABLE_DOC_EXTENSIONS):
        return DwsDocContentResult(
            "unsupported_type",
            node_id=clean_id,
            title=info_title,
            doc_url=info_url,
            extension=info_ext or info_ntype,
        )

    # 2. Fetch Markdown body under the still-valid personal grant.
    content_status, content_payloads = client.call_tool(
        SERVER_DOC,
        MCP_TOOL_DOC_CONTENT,
        {"nodeId": clean_id, "format": "markdown"},
        access_token,
        request_id=3,
    )
    if grant_is_current() is not True:
        return DwsDocContentResult("denied")
    if content_status != "ok":
        return DwsDocContentResult(
            "denied" if content_status == "denied" else "unavailable",
            node_id=clean_id,
            title=info_title,
            doc_url=info_url,
            extension=info_ext,
        )

    body_obj = next(
        (part for part in (content_payloads or ()) if isinstance(part.get("markdown"), str)),
        None,
    )
    if not isinstance(body_obj, dict):
        return DwsDocContentResult("unavailable", node_id=clean_id, title=info_title, doc_url=info_url, extension=info_ext)
    returned_id = body_obj.get("nodeId")
    if isinstance(returned_id, str) and returned_id.strip() and returned_id.strip() != clean_id:
        return DwsDocContentResult("unavailable", node_id=clean_id)

    final_title = (
        _clean_single_line(body_obj["title"], max_len=MAX_DOC_TITLE_CHARS)
        if isinstance(body_obj.get("title"), str) and body_obj["title"].strip()
        else info_title
    )
    final_url = _safe_dingtalk_doc_url(body_obj.get("docUrl")) or info_url
    cleaned_md, truncated = _clean_markdown(body_obj["markdown"], max_chars=max_chars)
    if grant_is_current() is not True:
        return DwsDocContentResult("denied")
    return DwsDocContentResult(
        "ok",
        node_id=clean_id,
        title=final_title,
        doc_url=final_url,
        extension=info_ext or "adoc",
        content=cleaned_md,
        truncated=truncated,
    )
