"""Model-facing tools for C09 document search and C10 document Markdown reading."""
from dataclasses import replace
import re

from eureka.integrations.dingtalk.dws_docs import (
    MAX_DOC_KEYWORD,
    VALID_RECENT_MODES,
    is_dingtalk_doc_url,
)
from eureka.tools.gateway_documents import DOC_READ_TOOL, DOC_SEARCH_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal

DOC_SEARCH_FUNCTION = "search_my_docs"
FIND_DOC_COMMAND = "/find-doc"
DOC_READ_FUNCTION = "read_my_doc_content"

_ALLOWED_DOC_SEARCH_KEYS = frozenset({"keyword", "extensions", "recent_mode", "folder"})
_ALLOWED_DOC_READ_KEYS = frozenset({"query", "keyword"})
_ALLOWED_DOC_READ_SUMMARY_KEYS = frozenset({"query", "keyword", "summarize", "focus"})
_MAX_SUMMARY_FOCUS = 120
_EXT_PATTERN = re.compile(r"[a-zA-Z0-9]{1,12}")
_MAX_EXTENSIONS = 5
_TITLE_QUOTES = "《》「」『』“”\"'‘’"


def _strip_doc_quotes(value: str) -> str:
    stripped = value.strip()
    unquoted = stripped.strip(_TITLE_QUOTES).strip()
    return unquoted or stripped


def _parse_doc_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(_ALLOWED_DOC_SEARCH_KEYS):
        raise ValueError("unexpected document search arguments")

    keyword: str | None = None
    raw_kw = arguments.get("keyword")
    if raw_kw not in (None, ""):
        if not isinstance(raw_kw, str):
            raise ValueError("invalid document search keyword")
        cleaned = _strip_doc_quotes(raw_kw)
        if not cleaned or len(cleaned) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned):
            raise ValueError("invalid document search keyword")
        keyword = cleaned

    extensions: list[str] = []
    raw_exts = arguments.get("extensions")
    if raw_exts is not None:
        if not isinstance(raw_exts, list) or len(raw_exts) > _MAX_EXTENSIONS:
            raise ValueError("invalid document extensions filter")
        seen: set[str] = set()
        for entry in raw_exts:
            if not isinstance(entry, str) or not _EXT_PATTERN.fullmatch(entry.strip()):
                raise ValueError("invalid document extension")
            norm = entry.strip().lower()
            if norm not in seen:
                seen.add(norm)
                extensions.append(norm)

    recent_mode: str | None = None
    raw_mode = arguments.get("recent_mode")
    if raw_mode not in (None, ""):
        if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in VALID_RECENT_MODES:
            raise ValueError("invalid document recent_mode")
        recent_mode = raw_mode.strip().lower()

    folder = arguments.get("folder")
    if folder is not None:
        if (not isinstance(folder, str) or not folder.strip() or not folder.isprintable() or recent_mode
                or (len(folder.strip()) > MAX_DOC_KEYWORD and not is_dingtalk_doc_url(folder.strip()))):
            raise ValueError("invalid folder scope")
        folder = folder.strip()

    return ToolProposal(
        DOC_SEARCH_TOOL,
        doc_folder=folder,
        doc_query=keyword,
        doc_extensions=tuple(extensions),
        doc_recent_mode=recent_mode,
    )


def _parse_doc_read_args(arguments, *, allow_summarize: bool = False) -> ToolProposal:
    allowed_keys = _ALLOWED_DOC_READ_SUMMARY_KEYS if allow_summarize else _ALLOWED_DOC_READ_KEYS
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(allowed_keys) or "query" not in arguments:
        raise ValueError("unexpected document read arguments")
    raw_q = arguments.get("query")
    if not isinstance(raw_q, str):
        raise ValueError("invalid document read query")
    cleaned = _strip_doc_quotes(raw_q)
    direct_url = is_dingtalk_doc_url(cleaned)
    if not cleaned or not all(ch.isprintable() for ch in cleaned) or (not direct_url and len(cleaned) > MAX_DOC_KEYWORD):
        raise ValueError("invalid document read query")

    content_kw: str | None = None
    raw_ckw = arguments.get("keyword")
    if raw_ckw not in (None, ""):
        if not isinstance(raw_ckw, str):
            raise ValueError("invalid document content keyword")
        cleaned_ckw = _strip_doc_quotes(raw_ckw)
        if not cleaned_ckw or len(cleaned_ckw) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned_ckw):
            raise ValueError("invalid document content keyword")
        content_kw = cleaned_ckw

    summarize = False
    focus: str | None = None
    if allow_summarize:
        raw_summarize = arguments.get("summarize")
        if raw_summarize is not None:
            if type(raw_summarize) is not bool:
                raise ValueError("invalid document summarize flag")
            summarize = raw_summarize
        raw_focus = arguments.get("focus")
        if raw_focus not in (None, ""):
            if not isinstance(raw_focus, str):
                raise ValueError("invalid document summary focus")
            cleaned_focus = " ".join(raw_focus.strip().split())
            if (not cleaned_focus or len(cleaned_focus) > _MAX_SUMMARY_FOCUS
                    or not all(ch.isprintable() for ch in cleaned_focus)):
                raise ValueError("invalid document summary focus")
            if not summarize:
                raise ValueError("focus requires summarize=true")
            focus = cleaned_focus
        if summarize and content_kw:
            raise ValueError("summarize cannot be combined with in-doc keyword search")

    return ToolProposal(
        DOC_READ_TOOL,
        doc_query=cleaned,
        doc_content_keyword=content_kw,
        doc_summarize=summarize,
        doc_summary_focus=focus,
    )


DOC_SEARCH = ModelTool(
    DOC_SEARCH_FUNCTION,
    DOC_SEARCH_TOOL,
    "Search or list DingTalk documents and files visible to the current requester (C09), e.g. "
    "'帮我找一下算力方案文档', '搜一下周报模板', '我最近看过哪些文档', '我最近编辑过哪些文档', '查一下我可见的多维表'. "
    "When a folder is specified, always pass folder separately and keyword for the requested term. "
    "This checks direct child filenames and supported file contents. Omit keyword to browse the folder. "
    "Never substitute a global search or try to read the folder itself. "
    "Omit `keyword` when the user asks to list recently visited or recently edited documents without a specific topic "
    "(set `recent_mode='edited'` for recently edited, or `'visited'` for recently viewed). "
    "Use this when the user wants to FIND or LIST documents; if the user explicitly asks to READ or VIEW "
    "the content of a specific document (by title OR pasted alidocs.dingtalk.com URL), call read_my_doc_content instead.",
    {
        "type": "object",
        "properties": {
            "folder": {
                "type": "string",
                "description": "Exact folder name or DingTalk folder link supplied by the user. No recent_mode.",
            },
            "keyword": {
                "type": "string",
                "description": (
                    f"OPTIONAL. Concise document title or content keyword (1-{MAX_DOC_KEYWORD} chars, "
                    "without surrounding quotes like 《》). Omit to list recent visited/edited documents."
                ),
            },
            "extensions": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "OPTIONAL. File extension filter (e.g. ['pdf'] for PDFs, ['able'] for AI tables, "
                    "['axls'] for spreadsheets, ['docx'] for Word, ['adoc'] for DingTalk online docs). "
                    "MUST OMIT when the user generically asks for '文档' or '文件' (which may be PDF/Word/PPT/adoc); "
                    "ONLY set when the user explicitly names a specific file format."
                ),
            },
            "recent_mode": {
                "type": "string",
                "enum": ["visited", "edited"],
                "description": (
                    "OPTIONAL. Only when `keyword` is omitted: 'visited' for recently viewed docs (default), "
                    "'edited' for recently edited/modified docs."
                ),
            },
        },
        "required": [],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_doc_search_args,
)


DOC_READ = ModelTool(
    DOC_READ_FUNCTION,
    DOC_READ_TOOL,
    "Read a specific DingTalk document or file (online doc adoc, PDF, Word docx, PowerPoint pptx, Excel xlsx, "
    "TXT, Markdown) — or extract "
    "contextual passages matching an in-doc `keyword` — by document title OR a pasted https://alidocs.dingtalk.com/... "
    "URL (C10), e.g. '读一下《北辰方案》的内容', '帮我看看这个文档 https://alidocs.dingtalk.com/i/nodes/...', "
    "'在《北辰方案》里找一下关于回滚的内容'. "
    "Call this DIRECTLY (do NOT call search_my_docs first — the server resolves URLs directly, searches titles, "
    "asks for clarification if multiple docs match, and reports unsupported file types honestly).",
    {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    f"Required document title/keyword (1-{MAX_DOC_KEYWORD} chars, without 《》) "
                    "OR a full https://alidocs.dingtalk.com/... document URL."
                ),
            },
            "keyword": {
                "type": "string",
                "description": (
                    f"OPTIONAL. In-document search term (1-{MAX_DOC_KEYWORD} chars, supports '词A|词B') "
                    "ONLY when the user asks to find specific passages/terms inside that document."
                ),
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_doc_read_args,
)


def doc_read_tool(*, summarize_enabled: bool = False) -> ModelTool:
    """Return the admitted read_my_doc_content contract, enabling summarize/focus only when approved."""
    if not summarize_enabled:
        return DOC_READ
    parameters = DOC_READ.function_schema()["function"]["parameters"]
    parameters["properties"]["summarize"] = {
        "type": "boolean",
        "description": (
            "OPTIONAL. Set true when the user asks to SUMMARIZE, recap, distill key points, "
            "risks, conclusions, or a specific angle of the document (e.g. '总结一下这份文档', "
            "'提炼核心结论和风险'). Leave false/omitted when the user wants raw text preview or "
            "in-doc keyword search. Cannot be combined with keyword."
        ),
    }
    parameters["properties"]["focus"] = {
        "type": "string",
        "description": (
            f"OPTIONAL (only when summarize=true, 1-{_MAX_SUMMARY_FOCUS} chars). "
            "Specific angle or question the user wants the summary to focus on "
            "(e.g. '成本预算与排期', '回滚方案与风险', '给管理层汇报的核心结论')."
        ),
    }
    return replace(
        DOC_READ,
        description=(
            DOC_READ.description
            + " Set summarize=true (and optional focus) when the user asks to summarize or analyze "
            "the document instead of reading raw excerpts."
        ),
        parameters=parameters,
        parse_arguments=lambda arguments: _parse_doc_read_args(arguments, allow_summarize=True),
    )


def with_recent_documents(count: int, *, positions=None, summarize_enabled: bool = False) -> ModelTool:
    """Extend the admitted read contract only for a delivered document list."""
    base = doc_read_tool(summarize_enabled=summarize_enabled)
    extra_keys = {"position", "keyword", "summarize", "focus"} if summarize_enabled else {"position", "keyword"}

    def parse(arguments):
        if not isinstance(arguments, dict) or "position" not in arguments:
            return base.parse_arguments(arguments)
        position = arguments["position"]
        allowed = positions if positions is not None else range(1, count + 1)
        if (type(position) is not int or position not in allowed
                or set(arguments) - extra_keys):
            raise ValueError("invalid document position")
        forward = {"query": f"第{position}份文档"}
        if "keyword" in arguments:
            forward["keyword"] = arguments["keyword"]
        if summarize_enabled:
            if "summarize" in arguments:
                forward["summarize"] = arguments["summarize"]
            if "focus" in arguments:
                forward["focus"] = arguments["focus"]
        proposal = base.parse_arguments(forward)
        return replace(proposal, recent_doc_position=position)

    parameters = base.function_schema()["function"]["parameters"]
    parameters["required"] = []
    parameters["properties"]["query"]["description"] = "Explicit title or URL. Omit when using position."
    parameters["properties"]["position"] = {
        "type": "integer", "minimum": 1, "maximum": count,
        "description": "1-based index in the last reply. Use only for explicit references to that reply.",
    }
    if positions:
        parameters["properties"]["position"] = {
            "type": "integer", "enum": positions,
            "description": "Number from the verified document reference. D2 always means position 2.",
        }
    return replace(base, parameters=parameters, parse_arguments=parse,
                   description=base.description + " Supply exactly one of query or position. "
                   "For a reference like 第二份 use position=2. If ambiguous, call no tool.")
