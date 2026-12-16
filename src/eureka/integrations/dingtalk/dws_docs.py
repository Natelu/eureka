"""C09 document search, C10 scoped/full reading, and internal doc channels over DWS Doc MCP."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import io
import json
import re
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zipfile
from zoneinfo import ZoneInfo

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient,
    DwsMcpSettings,
    SERVER_DOC,
)
from eureka.integrations.dingtalk.ooxml import (
    EncryptedOOXMLError,
    OfficeSectionSpan,
    OOXMLSecurityError,
    extract_docx_text,
    extract_pptx_text,
    extract_xlsx_text,
)

MCP_TOOL_SEARCH_DOCS = "search_documents"
MCP_TOOL_RECENT_DOCS = "get_recent_list"
MCP_TOOL_DOC_INFO = "get_document_info"
MCP_TOOL_DOC_CONTENT = "get_document_content"
MCP_TOOL_DOWNLOAD_FILE = "download_file"
MCP_TOOL_LIST_NODES = "list_nodes"
MCP_TOOL_LIST_VERSIONS = "list_doc_versions"
MCP_TOOL_LIST_PERMISSIONS = "list_permission"
DOC_PAGE_SIZE = 10
MAX_DOC_PAGE_SIZE = 30
DOC_PAGE_BUDGET = 3
RECENT_PAGE_SIZE = 15
RECENT_PAGE_BUDGET = 2
NODES_PAGE_SIZE = 20
VERSIONS_PAGE_SIZE = 20
PERMISSIONS_PAGE_SIZE = 30
MAX_DOC_KEYWORD = 64
MAX_DOC_TITLE_CHARS = 120
MAX_DOC_CONTENT_CHARS = 8000
MAX_SEARCHABLE_TEXT_CHARS = 150_000
MAX_DOWNLOAD_FILE_BYTES = 8 * 1024 * 1024
MAX_PDF_PAGES = 80
MAX_KEYWORD_MATCHES = 8
VALID_DOC_SCOPES = frozenset({"full", "outline", "section", "range"})
VALID_RECENT_MODES = frozenset({"visited", "edited"})
VALID_PERMISSION_ROLES = frozenset({"OWNER", "MANAGER", "EDITOR", "DOWNLOADER", "READER"})
ONLINE_DOC_EXTENSIONS = frozenset({"adoc"})
DOWNLOADABLE_TEXT_EXTENSIONS = frozenset({"pdf", "docx", "pptx", "xlsx", "txt", "md", "markdown"})
READABLE_DOC_EXTENSIONS = ONLINE_DOC_EXTENSIONS | DOWNLOADABLE_TEXT_EXTENSIONS
SHANGHAI = ZoneInfo("Asia/Shanghai")

DOC_TYPE_LABELS = {
    "adoc": "在线文档",
    "able": "多维表",
    "axls": "在线表格",
    "amind": "脑图",
    "aboard": "白板",
    "folder": "文件夹",
    "cofolder": "团队文件夹",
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
    return _limit_markdown(_markdown_chars(value), max_chars)


def _markdown_chars(value: str) -> str:
    return "".join(ch for ch in value if ch.isprintable() or ch in ("\n", "\t"))


def _limit_markdown(value: str, max_chars: int) -> tuple[str, bool]:
    cleaned = value.strip()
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


def is_dingtalk_doc_url(raw: object) -> bool:
    return bool(_safe_dingtalk_doc_url(raw))


def _parse_timestamp(raw: object) -> datetime | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        seconds = raw / 1000.0 if raw > 10_000_000_000 else float(raw)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.isdigit():
            return _parse_timestamp(int(text))
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=SHANGHAI).astimezone(timezone.utc)
            except ValueError:
                continue
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            if dt.utcoffset() is None:
                dt = dt.replace(tzinfo=SHANGHAI)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


_parse_ms_timestamp = _parse_timestamp


def _valid_node_id(raw: object) -> str | None:
    if (not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 128
            or any(ch.isspace() or not ch.isprintable() for ch in raw.strip())):
        return None
    return raw.strip()


def _valid_doc_target(raw: object) -> str | None:
    """Accept either a canonical nodeId (dentryUuid) or a verified https://*.dingtalk.com doc URL."""
    url = _safe_dingtalk_doc_url(raw)
    if url:
        return url
    return _valid_node_id(raw)


def _valid_block_id(raw: object) -> str | None:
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
    has_children: bool = False
    workspace_id: str = ""

    @property
    def type_label(self) -> str:
        ext = (self.extension or "").lower()
        if ext in DOC_TYPE_LABELS:
            return DOC_TYPE_LABELS[ext]
        if self.node_type == "folder":
            return "文件夹"
        return ext.upper() if ext else "文档"

    @property
    def is_folder(self) -> bool:
        return self.node_type == "folder" or (self.extension or "").lower() in {"folder", "cofolder"}

    @property
    def is_readable_markdown(self) -> bool:
        return not self.is_folder and (self.extension or "").lower() in READABLE_DOC_EXTENSIONS


@dataclass(frozen=True)
class DwsDocSearchResult:
    status: str  # "ok", "no_match", "partial", "denied", "unavailable"
    items: tuple[DwsDocItem, ...] = ()


@dataclass(frozen=True)
class DwsDocHeading:
    block_id: str
    level: int
    text: str


@dataclass(frozen=True)
class DwsPdfPageSpan:
    page_number: int
    start: int
    end: int


@dataclass(frozen=True)
class DwsDocContentResult:
    status: str  # "ok", "unsupported_type", "file_too_large", "empty_text", "not_found", "denied", "unavailable"
    node_id: str = ""
    title: str = ""
    doc_url: str = ""
    extension: str = ""
    content: str = field(default="", repr=False)
    truncated: bool = False
    scope: str = "full"
    outline: tuple[DwsDocHeading, ...] = field(default=(), repr=False)
    pdf_pages: tuple[DwsPdfPageSpan, ...] = ()
    office_sections: tuple[OfficeSectionSpan, ...] | None = None
    failure_stage: str = ""


@dataclass(frozen=True)
class DwsDocVersion:
    version: int
    version_type: str = ""
    user_id: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class DwsDocVersionsResult:
    status: str  # "ok", "no_match", "partial", "denied", "unavailable"
    node_id: str = ""
    versions: tuple[DwsDocVersion, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class DwsDocPermission:
    member_id: str
    name: str
    member_type: str
    role: str
    outer: bool = False


@dataclass(frozen=True)
class DwsDocPermissionsResult:
    status: str  # "ok", "no_match", "partial", "denied", "unavailable"
    node_id: str = ""
    permissions: tuple[DwsDocPermission, ...] = field(default=(), repr=False)
    total_count: int | None = None


@dataclass(frozen=True)
class DocKeywordMatch:
    snippet: str = field(repr=False)
    page_number: int | None = None
    slide_number: int | None = None
    sheet_name: str = field(default="", repr=False)


def extract_doc_keyword_matches(
    markdown: str,
    keyword: str,
    *,
    pdf_pages: tuple[DwsPdfPageSpan, ...] = (),
    office_sections: tuple[OfficeSectionSpan, ...] | None = None,
    max_matches: int = MAX_KEYWORD_MATCHES,
    context_chars: int = 40,
) -> tuple[DocKeywordMatch, ...]:
    """Collect literal keyword matches within their source page, slide or sheet."""
    if (not isinstance(markdown, str) or not markdown.strip() or not isinstance(keyword, str)
            or max_matches < 1 or context_chars < 0):
        return ()
    terms = [part.strip() for part in keyword.split("|") if part.strip()]
    if not terms:
        return ()
    pattern = re.compile("|".join(re.escape(term) for term in terms), re.IGNORECASE)
    if pdf_pages:
        sections = ((page.page_number, None, "", markdown[page.start:page.end]) for page in pdf_pages)
    elif office_sections is not None:
        sections = (
            (None, section.slide_number, section.sheet_name, markdown[section.start:section.end])
            for section in office_sections
        )
    else:
        sections = ((None, None, "", markdown.strip()),)
    excerpts: list[DocKeywordMatch] = []
    for page_number, slide_number, sheet_name, text in sections:
        last_end = 0
        for match in pattern.finditer(text):
            if match.end() <= last_end:
                continue
            start = max(0, match.start() - context_chars)
            end = min(len(text), match.end() + context_chars)
            snippet = text[start:end].strip()
            prefix = "…" if start else ""
            suffix = "…" if end < len(text) else ""
            excerpts.append(DocKeywordMatch(
                f"{prefix}{snippet}{suffix}", page_number=page_number,
                slide_number=slide_number, sheet_name=sheet_name,
            ))
            last_end = end
            if len(excerpts) >= max_matches:
                return tuple(excerpts)
    return tuple(excerpts)


def _jsonml_plain_text(node) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        start = 2 if len(node) > 1 and isinstance(node[1], dict) else 1
        return "".join(_jsonml_plain_text(child) for child in node[start:])
    return ""


def _parse_jsonml_outline(raw_jsonml) -> tuple[tuple[DwsDocHeading, ...], str]:
    parsed = json.loads(raw_jsonml) if isinstance(raw_jsonml, str) else raw_jsonml
    if not isinstance(parsed, list):
        return (), ""
    headings: list[DwsDocHeading] = []

    def walk(node):
        if not isinstance(node, list) or not node:
            return
        tag = str(node[0]).lower()
        attrs = node[1] if len(node) > 1 and isinstance(node[1], dict) else {}
        start = 2 if len(node) > 1 and isinstance(node[1], dict) else 1
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            text = _clean_single_line(_jsonml_plain_text(node), max_len=MAX_DOC_TITLE_CHARS)
            if text:
                bid = ""
                for key in ("id", "uuid", "blockId", "block_id"):
                    val = attrs.get(key)
                    if isinstance(val, str) and val.strip():
                        bid = val.strip()
                        break
                headings.append(DwsDocHeading(block_id=bid, level=int(tag[1]), text=text))
            return
        for child in node[start:]:
            walk(child)

    walk(parsed)
    lines = [
        f"{'  ' * (h.level - 1)}- [H{h.level}] {h.text}" + (f" (blockId={h.block_id})" if h.block_id else "")
        for h in headings
    ]
    return tuple(headings), "\n".join(lines)


def _jsonml_table_markdown(node: list) -> str:
    rows: list[tuple[bool, list[str]]] = []

    def collect(part, in_header=False):
        if not isinstance(part, list) or not part:
            return
        tag = str(part[0]).lower()
        start = 2 if len(part) > 1 and isinstance(part[1], dict) else 1
        if tag in ("table", "thead", "tbody", "tfoot"):
            for child in part[start:]:
                collect(child, in_header=tag == "thead")
        elif tag == "tr":
            cells = [child for child in part[start:] if isinstance(child, list) and child
                     and str(child[0]).lower() in ("td", "th")]
            if cells:
                has_header = in_header or any(str(cell[0]).lower() == "th" for cell in cells)
                text = [_clean_single_line(_jsonml_plain_text(cell), max_len=200)
                        .replace("\\", "\\\\").replace("|", "\\|") for cell in cells]
                rows.append((has_header, text))

    collect(node)
    if not rows:
        return ""
    width = max(len(cells) for _, cells in rows)

    def render(cells):
        return "| " + " | ".join(cells) + " |"

    header = rows.pop(0)[1] if rows[0][0] else []
    header = header + [""] * (width - len(header))
    return "\n".join([render(header), render(["---"] * width), *(render(cells) for _, cells in rows)])


def _render_jsonml_markdown(raw_jsonml, *, max_chars: int) -> tuple[str, bool]:
    parsed = json.loads(raw_jsonml) if isinstance(raw_jsonml, str) else raw_jsonml
    if not isinstance(parsed, list):
        return "", False
    blocks: list[str] = []

    def walk(node):
        if not isinstance(node, list) or not node:
            return
        tag = str(node[0]).lower()
        start = 2 if len(node) > 1 and isinstance(node[1], dict) else 1
        if tag in ("fragment", "root", "doc", "body", "section", "div", "ul", "ol"):
            for child in node[start:]:
                walk(child)
            return
        if tag in ("table", "thead", "tbody", "tfoot", "tr"):
            table = _jsonml_table_markdown(node)
            if table:
                blocks.append(table)
            return
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            txt = _clean_single_line(_jsonml_plain_text(node), max_len=MAX_DOC_TITLE_CHARS)
            if txt:
                blocks.append(f"{'#' * int(tag[1])} {txt}")
            return
        if tag == "li":
            txt = _clean_single_line(_jsonml_plain_text(node), max_len=500)
            if txt:
                blocks.append(f"- {txt}")
            return
        txt = _jsonml_plain_text(node).strip()
        if txt:
            blocks.append(txt)

    walk(parsed)
    return _clean_markdown("\n\n".join(blocks), max_chars=max_chars)


def _download_file_bytes(
    resource_url: str,
    headers: dict | None = None,
    *,
    max_bytes: int = MAX_DOWNLOAD_FILE_BYTES,
) -> tuple[str, bytes]:
    """Stream-download a DingTalk-signed file URL strictly into memory with a hard size cap."""
    if not isinstance(resource_url, str) or not resource_url.strip():
        return "unavailable", b""
    url = resource_url.strip()
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname
            or any(ch.isspace() or not ch.isprintable() for ch in url)):
        return "unavailable", b""

    req_headers: dict[str, str] = {}
    if isinstance(headers, dict):
        for k, v in headers.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip():
                req_headers[k.strip()] = v

    try:
        resp = requests.get(
            url,
            headers=req_headers,
            allow_redirects=False,
            timeout=(3, 15),
            stream=True,
        )
    except requests.RequestException:
        return "unavailable", b""

    try:
        if resp.status_code in (401, 403):
            return "denied", b""
        if resp.status_code != 200:
            return "unavailable", b""
        raw_len = resp.headers.get("content-length") if isinstance(resp.headers, Mapping) else None
        try:
            content_length = int(raw_len) if isinstance(raw_len, str) else 0
        except ValueError:
            content_length = 0
        if content_length > max_bytes:
            return "file_too_large", b""
        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            if len(buf) + len(chunk) > max_bytes:
                return "file_too_large", b""
            buf.extend(chunk)
        return "ok", bytes(buf)
    except requests.RequestException:
        return "unavailable", b""
    finally:
        close = getattr(resp, "close", None)
        if callable(close):
            close()


def _extract_plain_text(raw_bytes: bytes, *, max_chars: int) -> tuple[str, bool]:
    text: str | None = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")
    return _clean_markdown(text, max_chars=max_chars)


def _extract_docx_text(raw_bytes: bytes, *, max_chars: int) -> tuple[str, bool]:
    raw_text, early_cut = extract_docx_text(raw_bytes, max_chars=max_chars)
    cleaned, cut = _clean_markdown(raw_text, max_chars=max_chars)
    return cleaned, (early_cut or cut)


def _extract_office_file_text(
    raw_bytes: bytes, *, max_chars: int, extension: str,
) -> tuple[str, bool, tuple[OfficeSectionSpan, ...]]:
    raw_spans: list[OfficeSectionSpan] = []
    extractor = extract_pptx_text if extension == "pptx" else extract_xlsx_text
    raw_text, early_cut = extractor(raw_bytes, max_chars=max_chars, section_spans=raw_spans)

    # Both extractors start with a generated heading. Clean each span with its preceding
    # heading so removal of control characters cannot shift later keyword locations.
    chunks: list[str] = []
    spans: list[OfficeSectionSpan] = []
    raw_end = clean_end = 0
    for span in raw_spans:
        heading = _markdown_chars(raw_text[raw_end:span.start])
        body = _markdown_chars(raw_text[span.start:span.end])
        chunks.extend((heading, body))
        start = clean_end + len(heading)
        clean_end = start + len(body)
        raw_end = span.end
        spans.append(replace(span, start=start, end=clean_end))

    cleaned, cut = _limit_markdown("".join(chunks), max_chars)
    visible_sections = tuple(
        replace(span, end=min(span.end, len(cleaned)))
        for span in spans if span.start < min(span.end, len(cleaned))
    )
    return cleaned, (early_cut or cut), visible_sections


def _extract_pdf_text(
    raw_bytes: bytes, *, max_chars: int, max_pages: int = MAX_PDF_PAGES,
) -> tuple[str, bool, tuple[DwsPdfPageSpan, ...]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise PermissionError("encrypted pdf")
        except Exception as exc:
            raise PermissionError("encrypted pdf") from exc

    total_pages = len(reader.pages)
    limit_pages = min(total_pages, max_pages)
    chunks: list[str] = []
    pages: list[DwsPdfPageSpan] = []
    total_len = 0
    truncated = total_pages > max_pages

    for idx in range(limit_pages):
        page_text, page_cut = _clean_markdown(reader.pages[idx].extract_text() or "", max_chars=max_chars)
        if not page_text:
            continue
        label = f"[第 {idx + 1} 页]\n"
        start = total_len + len(label)
        end = start + len(page_text)
        pages.append(DwsPdfPageSpan(idx + 1, start, end))
        chunks.append(label + page_text)
        total_len = end + 2
        truncated |= page_cut
        if total_len >= max_chars:
            if idx + 1 < total_pages:
                truncated = True
            break

    cleaned, cut = _clean_markdown("\n\n".join(chunks), max_chars=max_chars)
    visible_pages = tuple(
        DwsPdfPageSpan(page.page_number, page.start, min(page.end, len(cleaned)))
        for page in pages if page.start < len(cleaned)
    )
    return cleaned, (truncated or cut), visible_pages


def _extract_downloaded_file_text(
    extension: str,
    raw_bytes: bytes,
    *,
    max_chars: int,
) -> DwsDocContentResult:
    """Extract bounded text and any source locations from the downloaded file."""
    ext = (extension or "").lower()
    pages: tuple[DwsPdfPageSpan, ...] = ()
    office_sections: tuple[OfficeSectionSpan, ...] | None = None
    try:
        if ext in ("txt", "md", "markdown"):
            text, truncated = _extract_plain_text(raw_bytes, max_chars=max_chars)
        elif ext == "docx":
            text, truncated = _extract_docx_text(raw_bytes, max_chars=max_chars)
        elif ext in ("pptx", "xlsx"):
            text, truncated, office_sections = _extract_office_file_text(
                raw_bytes, max_chars=max_chars, extension=ext,
            )
        elif ext == "pdf":
            text, truncated, pages = _extract_pdf_text(raw_bytes, max_chars=max_chars)
        else:
            return DwsDocContentResult("unsupported_type")
    except (OOXMLSecurityError, OverflowError):
        return DwsDocContentResult("file_too_large")
    except (EncryptedOOXMLError, PermissionError):
        return DwsDocContentResult("unsupported_type")
    except (zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, Exception):
        return DwsDocContentResult("unavailable")

    if not text.strip():
        return DwsDocContentResult("empty_text")
    return DwsDocContentResult(
        "ok", content=text, truncated=truncated, pdf_pages=pages, office_sections=office_sections,
    )


def verify_doc_principal(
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


_verify_principal = verify_doc_principal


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
    page_size: int = DOC_PAGE_SIZE,
    page_budget: int = DOC_PAGE_BUDGET,
    stop_when: Callable[[tuple[DwsDocItem, ...]], bool] | None = None,
    client: DwsMcpClient | None = None,
    principal_verified: bool = False,
) -> DwsDocSearchResult:
    """C09 document search over employee-scoped DWS Doc MCP (`search_documents`)."""
    cleaned_kw = keyword.strip() if isinstance(keyword, str) and keyword.strip() else None
    if cleaned_kw is not None and (
        len(cleaned_kw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_kw)
    ):
        return DwsDocSearchResult("unavailable")
    if type(page_size) is not int or not 1 <= page_size <= MAX_DOC_PAGE_SIZE:
        return DwsDocSearchResult("unavailable")
    if page_budget < 1:
        return DwsDocSearchResult("unavailable")
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocSearchResult("denied")

    mcp_client = client if client is not None else DwsMcpClient(settings)
    if not principal_verified:
        verified = _verify_principal(mcp_client, principal, access_token, grant_is_current)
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
        arguments: dict[str, object] = {"pageSize": page_size}
        if cleaned_kw is not None:
            arguments["keyword"] = cleaned_kw
        if extensions:
            arguments["extensions"] = list(extensions)
        if page_token is not None:
            arguments["pageToken"] = page_token

        call_status, payloads = mcp_client.call_tool(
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

        for item in page_items:
            if item.node_id not in seen_ids:
                seen_ids.add(item.node_id)
                collected.append(item)

        if not has_more:
            complete = True
            break
        if not next_token or next_token in seen_tokens:
            break
        if stop_when is not None and stop_when(tuple(collected)):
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
    scope: str = "full",
    max_depth: int | None = None,
    start_block_id: str | None = None,
    end_block_id: str | None = None,
    history_version: int | None = None,
    client: DwsMcpClient | None = None,
    principal_verified: bool = False,
    known_doc: DwsDocItem | None = None,
) -> DwsDocContentResult:
    """C10 document content reader over employee-scoped DWS Doc MCP (full Markdown or scoped JSONML)."""
    clean_target = _valid_doc_target(node_id)
    if clean_target is None or max_chars < 1 or scope not in VALID_DOC_SCOPES:
        return DwsDocContentResult("unavailable")
    if max_depth is not None and (type(max_depth) is not int or not 1 <= max_depth <= 6):
        return DwsDocContentResult("unavailable")
    if history_version is not None and (type(history_version) is not int or history_version < 0):
        return DwsDocContentResult("unavailable")
    clean_start_bid = _valid_block_id(start_block_id) if start_block_id is not None else None
    clean_end_bid = _valid_block_id(end_block_id) if end_block_id is not None else None
    if start_block_id is not None and clean_start_bid is None:
        return DwsDocContentResult("unavailable")
    if end_block_id is not None and clean_end_bid is None:
        return DwsDocContentResult("unavailable")
    if scope in ("section", "range") and clean_start_bid is None:
        return DwsDocContentResult("unavailable")
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocContentResult("denied")

    mcp_client = client if client is not None else DwsMcpClient(settings)
    if not principal_verified:
        verified = _verify_principal(mcp_client, principal, access_token, grant_is_current)
        if verified != "ok":
            return DwsDocContentResult(verified)

    # 1. Resolve canonical nodeId and metadata first (or reuse metadata returned milliseconds ago by search).
    target_is_url = is_dingtalk_doc_url(clean_target)
    reuse_known = (
        known_doc is not None
        and not target_is_url
        and known_doc.node_id == clean_target
        and bool((known_doc.extension or "").strip())
    )
    if reuse_known:
        if grant_is_current() is not True:
            return DwsDocContentResult("denied")
        resolved_id = known_doc.node_id
        info_title = _clean_single_line(known_doc.name, max_len=MAX_DOC_TITLE_CHARS) if known_doc.name else ""
        info_url = _safe_dingtalk_doc_url(known_doc.doc_url)
        info_ext = known_doc.extension.strip().lower()
        info_ntype = (known_doc.node_type or "file").strip().lower()
    else:
        info_status, info_payloads = mcp_client.call_tool(
            SERVER_DOC,
            MCP_TOOL_DOC_INFO,
            {"nodeId": clean_target},
            access_token,
            request_id=2,
        )
        if grant_is_current() is not True:
            return DwsDocContentResult("denied")
        if info_status != "ok":
            return DwsDocContentResult("denied" if info_status == "denied" else "unavailable", node_id="" if target_is_url else clean_target,
                                       failure_stage="metadata")

        info_obj = next(
            (part for part in (info_payloads or ()) if isinstance(part.get("nodeId"), str)),
            None,
        )
        resolved_id = _valid_node_id(info_obj.get("nodeId")) if isinstance(info_obj, dict) else None
        if resolved_id is None or (not target_is_url and resolved_id != clean_target):
            return DwsDocContentResult("not_found", node_id="" if target_is_url else clean_target)

        info_title = (
            _clean_single_line(info_obj["name"], max_len=MAX_DOC_TITLE_CHARS)
            if isinstance(info_obj.get("name"), str) and info_obj["name"].strip()
            else ""
        )
        info_url = _safe_dingtalk_doc_url(info_obj.get("docUrl")) or (clean_target if target_is_url else "")
        info_ext = info_obj.get("extension").strip().lower() if isinstance(info_obj.get("extension"), str) else ""
        info_ntype = info_obj.get("nodeType").strip().lower() if isinstance(info_obj.get("nodeType"), str) else "file"

    if info_ntype == "folder" or (info_ext and info_ext not in READABLE_DOC_EXTENSIONS):
        return DwsDocContentResult(
            "unsupported_type",
            node_id=resolved_id,
            title=info_title,
            doc_url=info_url,
            extension=info_ext or info_ntype,
            scope=scope,
        )

    # 2a. Downloadable binary/text files (pdf / docx / pptx / xlsx / txt / md): in-memory streaming with hard caps.
    if info_ext in DOWNLOADABLE_TEXT_EXTENSIONS:
        if scope != "full" or history_version is not None:
            return DwsDocContentResult(
                "unsupported_type",
                node_id=resolved_id,
                title=info_title,
                doc_url=info_url,
                extension=info_ext,
                scope=scope,
            )
        dl_status, dl_payloads = mcp_client.call_tool(
            SERVER_DOC,
            MCP_TOOL_DOWNLOAD_FILE,
            {"nodeId": resolved_id},
            access_token,
            request_id=3,
        )
        if grant_is_current() is not True:
            return DwsDocContentResult("denied")
        if dl_status != "ok":
            return DwsDocContentResult(
                "denied" if dl_status == "denied" else "unavailable", failure_stage="download",
                node_id=resolved_id,
                title=info_title,
                doc_url=info_url,
                extension=info_ext,
                scope=scope,
            )
        dl_obj = next(
            (part for part in (dl_payloads or ()) if isinstance(part, dict) and ("resourceUrl" in part or "resourceUrls" in part)),
            None,
        )
        if not isinstance(dl_obj, dict):
            return DwsDocContentResult(
                "unavailable", failure_stage="download", node_id=resolved_id, title=info_title, doc_url=info_url, extension=info_ext, scope=scope,
            )
        reported_size = dl_obj.get("fileSize")
        if type(reported_size) is int and reported_size > MAX_DOWNLOAD_FILE_BYTES:
            return DwsDocContentResult(
                "file_too_large", node_id=resolved_id, title=info_title, doc_url=info_url, extension=info_ext, scope=scope,
            )
        raw_url = dl_obj.get("resourceUrl")
        if isinstance(raw_url, list):
            raw_url = raw_url[0] if raw_url else ""
        elif not isinstance(raw_url, str):
            rurls = dl_obj.get("resourceUrls")
            raw_url = rurls[0] if isinstance(rurls, list) and rurls else ""
        file_status, raw_bytes = _download_file_bytes(raw_url, dl_obj.get("headers"), max_bytes=MAX_DOWNLOAD_FILE_BYTES)
        if grant_is_current() is not True:
            return DwsDocContentResult("denied")
        if file_status != "ok":
            return DwsDocContentResult(
                file_status, failure_stage="download", node_id=resolved_id, title=info_title, doc_url=info_url, extension=info_ext, scope=scope,
            )
        extracted = _extract_downloaded_file_text(info_ext, raw_bytes, max_chars=max_chars)
        if grant_is_current() is not True:
            return DwsDocContentResult("denied")
        return replace(
            extracted,
            failure_stage="parse" if extracted.status == "unavailable" else "",
            node_id=resolved_id,
            title=info_title,
            doc_url=info_url,
            extension=info_ext,
            scope=scope,
        )

    # 2b. DingTalk online document (adoc): fetch body under the still-valid personal grant.
    # DingTalk requires format="jsonml" whenever scope != "full".
    use_jsonml = scope != "full"
    content_args: dict[str, object] = {
        "nodeId": resolved_id,
        "format": "jsonml" if use_jsonml else "markdown",
    }
    if use_jsonml:
        content_args["scope"] = scope
        if max_depth is not None:
            content_args["maxDepth"] = max_depth
        if clean_start_bid is not None:
            content_args["startBlockId"] = clean_start_bid
        if clean_end_bid is not None and scope == "range":
            content_args["endBlockId"] = clean_end_bid
    if history_version is not None:
        content_args["historyVersion"] = history_version

    content_status, content_payloads = mcp_client.call_tool(
        SERVER_DOC,
        MCP_TOOL_DOC_CONTENT,
        content_args,
        access_token,
        request_id=3,
    )
    if grant_is_current() is not True:
        return DwsDocContentResult("denied")
    if content_status != "ok":
        return DwsDocContentResult(
            "denied" if content_status == "denied" else "unavailable", failure_stage="content",
            node_id=resolved_id,
            title=info_title,
            doc_url=info_url,
            extension=info_ext,
            scope=scope,
        )

    expected_field = "jsonml" if use_jsonml else "markdown"
    body_obj = next(
        (part for part in (content_payloads or ()) if expected_field in part and part.get(expected_field) is not None),
        None,
    )
    if not isinstance(body_obj, dict):
        return DwsDocContentResult("unavailable", failure_stage="invalid_response", node_id=resolved_id, title=info_title, doc_url=info_url, extension=info_ext, scope=scope)
    returned_id = body_obj.get("nodeId")
    if isinstance(returned_id, str) and returned_id.strip() and returned_id.strip() != resolved_id:
        return DwsDocContentResult("unavailable", failure_stage="invalid_response", node_id=resolved_id, scope=scope)

    final_title = (
        _clean_single_line(body_obj["title"], max_len=MAX_DOC_TITLE_CHARS)
        if isinstance(body_obj.get("title"), str) and body_obj["title"].strip()
        else info_title
    )
    final_url = _safe_dingtalk_doc_url(body_obj.get("docUrl")) or info_url

    outline: tuple[DwsDocHeading, ...] = ()
    if use_jsonml:
        try:
            if scope == "outline":
                outline, raw_text = _parse_jsonml_outline(body_obj["jsonml"])
                cleaned_md, truncated = _clean_markdown(raw_text, max_chars=max_chars)
            else:
                cleaned_md, truncated = _render_jsonml_markdown(body_obj["jsonml"], max_chars=max_chars)
        except (TypeError, ValueError):
            return DwsDocContentResult("unavailable", node_id=resolved_id, title=final_title, doc_url=final_url, extension=info_ext, scope=scope)
    else:
        if not isinstance(body_obj.get("markdown"), str):
            return DwsDocContentResult("unavailable", node_id=resolved_id, title=final_title, doc_url=final_url, extension=info_ext, scope=scope)
        cleaned_md, truncated = _clean_markdown(body_obj["markdown"], max_chars=max_chars)

    if grant_is_current() is not True:
        return DwsDocContentResult("denied")
    return DwsDocContentResult(
        "ok",
        node_id=resolved_id,
        title=final_title,
        doc_url=final_url,
        extension=info_ext or "adoc",
        content=cleaned_md,
        truncated=truncated,
        scope=scope,
        outline=outline,
    )


def _parse_doc_item_row(row: dict) -> DwsDocItem | None:
    node_id = _valid_node_id(row.get("nodeId"))
    if node_id is None:
        return None
    raw_name = row.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    ext_raw = row.get("extension")
    extension = ext_raw.strip().lower() if isinstance(ext_raw, str) and ext_raw.strip() else ""
    ntype_raw = row.get("nodeType")
    node_type = ntype_raw.strip().lower() if isinstance(ntype_raw, str) and ntype_raw.strip() else "file"
    ts = (
        _parse_timestamp(row.get("accessTime"))
        or _parse_timestamp(row.get("lastEditTime"))
        or _parse_timestamp(row.get("updateTime"))
        or _parse_timestamp(row.get("createTime"))
    )
    ws_raw = row.get("workspaceId")
    workspace_id = ws_raw.strip() if isinstance(ws_raw, str) and ws_raw.strip() else ""
    return DwsDocItem(
        node_id=node_id,
        name=_clean_single_line(raw_name, max_len=MAX_DOC_TITLE_CHARS),
        doc_url=_safe_dingtalk_doc_url(row.get("docUrl")),
        extension=extension,
        node_type=node_type,
        updated_at=ts,
        has_children=bool(row.get("hasChildren", False)),
        workspace_id=workspace_id,
    )


def list_recent_docs_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    grant_is_current: Callable[[], bool],
    operate_mode: str = "visited",
    max_results: int = RECENT_PAGE_SIZE,
    page_budget: int = RECENT_PAGE_BUDGET,
    client: DwsMcpClient | None = None,
    principal_verified: bool = False,
) -> DwsDocSearchResult:
    """List the requester's recently visited or edited DingTalk documents via `get_recent_list`."""
    if operate_mode not in VALID_RECENT_MODES:
        return DwsDocSearchResult("unavailable")
    if type(max_results) is not int or not 1 <= max_results <= 20:
        return DwsDocSearchResult("unavailable")
    if type(page_budget) is not int or not 1 <= page_budget <= 3:
        return DwsDocSearchResult("unavailable")
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocSearchResult("denied")

    mcp_client = client if client is not None else DwsMcpClient(settings)
    if not principal_verified:
        verified = _verify_principal(mcp_client, principal, access_token, grant_is_current)
        if verified != "ok":
            return DwsDocSearchResult(verified)

    op_code = 1 if operate_mode == "edited" else 0
    seen_ids: set[str] = set()
    seen_tokens: set[str] = set()
    collected: list[DwsDocItem] = []
    next_token: str | None = None
    complete = False

    for page_num in range(page_budget):
        if grant_is_current() is not True:
            return DwsDocSearchResult("denied")
        args: dict[str, object] = {"maxResults": max_results, "operateTypes": [op_code]}
        if next_token is not None:
            args["nextToken"] = next_token
        call_status, payloads = mcp_client.call_tool(
            SERVER_DOC,
            MCP_TOOL_RECENT_DOCS,
            args,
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

        pages = [part for part in (payloads or ()) if isinstance(part.get("recentItems"), list)]
        if not pages:
            return DwsDocSearchResult("unavailable")
        page = pages[-1]
        rows = page["recentItems"]
        if len(rows) > 50:
            return DwsDocSearchResult("unavailable")

        added = 0
        for row in rows:
            if not isinstance(row, dict):
                return DwsDocSearchResult("unavailable")
            if _valid_node_id(row.get("nodeId")) is None:
                return DwsDocSearchResult("unavailable")
            item = _parse_doc_item_row(row)
            if item is not None and item.node_id not in seen_ids:
                seen_ids.add(item.node_id)
                collected.append(item)
                added += 1

        has_more = page.get("hasMore")
        if has_more is False:
            complete = True
            break
        raw_cursor = page.get("nextCursor")
        cursor = raw_cursor.strip() if isinstance(raw_cursor, str) and raw_cursor.strip() else None
        if has_more is not True or not cursor or cursor in seen_tokens or added == 0:
            complete = False
            break
        seen_tokens.add(cursor)
        next_token = cursor

    if grant_is_current() is not True:
        return DwsDocSearchResult("denied")
    if not collected:
        return DwsDocSearchResult("no_match" if complete else "partial")
    return DwsDocSearchResult("ok" if complete else "partial", tuple(collected))


def list_doc_nodes_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    grant_is_current: Callable[[], bool],
    folder_id: str | None = None,
    workspace_id: str | None = None,
    page_budget: int = DOC_PAGE_BUDGET,
) -> DwsDocSearchResult:
    """Internal channel (`list_nodes`): list direct children of a folder, workspace, or My Docs root."""
    clean_folder = _valid_doc_target(folder_id) if folder_id is not None else None
    clean_ws = _valid_node_id(workspace_id) if workspace_id is not None else None
    if folder_id is not None and clean_folder is None:
        return DwsDocSearchResult("unavailable")
    if workspace_id is not None and clean_ws is None:
        return DwsDocSearchResult("unavailable")
    if type(page_budget) is not int or not 1 <= page_budget <= 5:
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
        args: dict[str, object] = {"pageSize": NODES_PAGE_SIZE}
        if clean_folder is not None:
            args["folderId"] = clean_folder
        elif clean_ws is not None:
            args["workspaceId"] = clean_ws
        if page_token is not None:
            args["pageToken"] = page_token

        call_status, payloads = client.call_tool(
            SERVER_DOC,
            MCP_TOOL_LIST_NODES,
            args,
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

        pages = [part for part in (payloads or ()) if isinstance(part.get("nodes"), list)]
        if not pages:
            return DwsDocSearchResult("unavailable")
        page = pages[-1]
        rows = page["nodes"]
        if len(rows) > 50:
            return DwsDocSearchResult("unavailable")

        added = 0
        for row in rows:
            if not isinstance(row, dict) or _valid_node_id(row.get("nodeId")) is None:
                return DwsDocSearchResult("unavailable")
            item = _parse_doc_item_row(row)
            if item is not None and item.node_id not in seen_ids:
                seen_ids.add(item.node_id)
                collected.append(item)
                added += 1

        has_more = page.get("hasMore")
        if has_more is False:
            complete = True
            break
        raw_next = page.get("nextPageToken")
        next_tok = raw_next.strip() if isinstance(raw_next, str) and raw_next.strip() else None
        if has_more is not True or not next_tok or next_tok in seen_tokens or added == 0:
            complete = False
            break
        seen_tokens.add(next_tok)
        page_token = next_tok

    if grant_is_current() is not True:
        return DwsDocSearchResult("denied")
    if not collected:
        return DwsDocSearchResult("no_match" if complete else "partial")
    return DwsDocSearchResult("ok" if complete else "partial", tuple(collected))


def list_doc_versions_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    node_id: str,
    grant_is_current: Callable[[], bool],
    page_budget: int = 2,
) -> DwsDocVersionsResult:
    """Internal channel (`list_doc_versions`): list version history for one verified document."""
    clean_target = _valid_doc_target(node_id)
    if clean_target is None or type(page_budget) is not int or not 1 <= page_budget <= 5:
        return DwsDocVersionsResult("unavailable")
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocVersionsResult("denied")

    client = DwsMcpClient(settings)
    verified = _verify_principal(client, principal, access_token, grant_is_current)
    if verified != "ok":
        return DwsDocVersionsResult(verified)

    seen_versions: set[int] = set()
    seen_cursors: set[str] = set()
    collected: list[DwsDocVersion] = []
    cursor: str | None = None
    complete = False

    for page_num in range(page_budget):
        if grant_is_current() is not True:
            return DwsDocVersionsResult("denied")
        args: dict[str, object] = {"nodeId": clean_target, "maxResults": VERSIONS_PAGE_SIZE}
        if cursor is not None:
            args["nextCursor"] = cursor
        call_status, payloads = client.call_tool(
            SERVER_DOC,
            MCP_TOOL_LIST_VERSIONS,
            args,
            access_token,
            request_id=2 + page_num,
        )
        if grant_is_current() is not True:
            return DwsDocVersionsResult("denied")
        if call_status != "ok":
            if call_status == "denied":
                return DwsDocVersionsResult("denied")
            if collected:
                complete = False
                break
            return DwsDocVersionsResult("unavailable", node_id=clean_target)

        pages = [part for part in (payloads or ()) if isinstance(part.get("versions"), list)]
        if not pages:
            return DwsDocVersionsResult("unavailable", node_id=clean_target)
        page = pages[-1]
        rows = page["versions"]
        if len(rows) > 50:
            return DwsDocVersionsResult("unavailable", node_id=clean_target)

        added = 0
        for row in rows:
            if not isinstance(row, dict):
                return DwsDocVersionsResult("unavailable", node_id=clean_target)
            ver = row.get("version")
            if type(ver) is not int or ver < 0:
                return DwsDocVersionsResult("unavailable", node_id=clean_target)
            if ver in seen_versions:
                continue
            seen_versions.add(ver)
            vtype = row.get("type").strip() if isinstance(row.get("type"), str) else ""
            uid = row.get("userId").strip() if isinstance(row.get("userId"), str) else ""
            collected.append(DwsDocVersion(
                version=ver,
                version_type=vtype,
                user_id=uid,
                created_at=_parse_timestamp(row.get("createTime")),
                updated_at=_parse_timestamp(row.get("updateTime")),
            ))
            added += 1

        has_more = page.get("hasMore")
        if has_more is False:
            complete = True
            break
        raw_next = page.get("nextCursor")
        next_c = raw_next.strip() if isinstance(raw_next, str) and raw_next.strip() else None
        if has_more is not True or not next_c or next_c in seen_cursors or added == 0:
            complete = False
            break
        seen_cursors.add(next_c)
        cursor = next_c

    if grant_is_current() is not True:
        return DwsDocVersionsResult("denied")
    if not collected:
        return DwsDocVersionsResult("no_match" if complete else "partial", node_id=clean_target)
    return DwsDocVersionsResult("ok" if complete else "partial", node_id=clean_target, versions=tuple(collected))


def list_doc_permissions_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    node_id: str,
    grant_is_current: Callable[[], bool],
    role_filter: tuple[str, ...] | None = None,
    page_budget: int = 2,
) -> DwsDocPermissionsResult:
    """Internal channel (`list_permission`): inspect collaborator roles on a visible document."""
    clean_target = _valid_doc_target(node_id)
    if clean_target is None or type(page_budget) is not int or not 1 <= page_budget <= 5:
        return DwsDocPermissionsResult("unavailable")
    norm_roles: list[str] = []
    if role_filter:
        for r in role_filter:
            if not isinstance(r, str) or r.strip().upper() not in VALID_PERMISSION_ROLES:
                return DwsDocPermissionsResult("unavailable")
            norm_roles.append(r.strip().upper())
    if not settings.allows_doc_search(principal) or not isinstance(access_token, str) or not access_token.strip():
        return DwsDocPermissionsResult("denied")

    client = DwsMcpClient(settings)
    verified = _verify_principal(client, principal, access_token, grant_is_current)
    if verified != "ok":
        return DwsDocPermissionsResult(verified)

    seen_keys: set[tuple[str, str, str]] = set()
    seen_tokens: set[str] = set()
    collected: list[DwsDocPermission] = []
    next_token: str | None = None
    total_count: int | None = None
    complete = False

    for page_num in range(page_budget):
        if grant_is_current() is not True:
            return DwsDocPermissionsResult("denied")
        args: dict[str, object] = {"nodeId": clean_target, "pageSize": PERMISSIONS_PAGE_SIZE}
        if norm_roles:
            args["filterRoleIds"] = norm_roles
        if next_token is not None:
            args["nextToken"] = next_token
        call_status, payloads = client.call_tool(
            SERVER_DOC,
            MCP_TOOL_LIST_PERMISSIONS,
            args,
            access_token,
            request_id=2 + page_num,
        )
        if grant_is_current() is not True:
            return DwsDocPermissionsResult("denied")
        if call_status != "ok":
            if call_status == "denied":
                return DwsDocPermissionsResult("denied")
            if collected:
                complete = False
                break
            return DwsDocPermissionsResult("unavailable", node_id=clean_target)

        pages = [part for part in (payloads or ()) if isinstance(part.get("permissions"), list)]
        if not pages:
            return DwsDocPermissionsResult("unavailable", node_id=clean_target)
        page = pages[-1]
        rows = page["permissions"]
        if len(rows) > 50:
            return DwsDocPermissionsResult("unavailable", node_id=clean_target)
        if type(page.get("totalCount")) is int and page["totalCount"] >= 0:
            total_count = page["totalCount"]

        added = 0
        for row in rows:
            if not isinstance(row, dict):
                return DwsDocPermissionsResult("unavailable", node_id=clean_target)
            member_id = _valid_node_id(row.get("id"))
            role = row.get("role").strip().upper() if isinstance(row.get("role"), str) and row.get("role").strip() else ""
            mtype = row.get("type").strip().upper() if isinstance(row.get("type"), str) and row.get("type").strip() else ""
            if member_id is None or not role:
                continue
            key = (mtype, member_id, role)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            name = (
                _clean_single_line(row["name"], max_len=60)
                if isinstance(row.get("name"), str) and row["name"].strip()
                else member_id
            )
            collected.append(DwsDocPermission(
                member_id=member_id,
                name=name,
                member_type=mtype or "UNKNOWN",
                role=role,
                outer=bool(row.get("outer", False)),
            ))
            added += 1

        has_more = page.get("hasMore")
        if has_more is False and page.get("truncated") is not True:
            complete = True
            break
        raw_next = page.get("nextToken")
        tok = raw_next.strip() if isinstance(raw_next, str) and raw_next.strip() else None
        if has_more is not True or not tok or tok in seen_tokens or added == 0:
            complete = False
            break
        seen_tokens.add(tok)
        next_token = tok

    if grant_is_current() is not True:
        return DwsDocPermissionsResult("denied")
    if not collected:
        return DwsDocPermissionsResult("no_match" if complete else "partial", node_id=clean_target, total_count=total_count)
    return DwsDocPermissionsResult(
        "ok" if complete else "partial",
        node_id=clean_target,
        permissions=tuple(collected),
        total_count=total_count,
    )
