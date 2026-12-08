"""Model-facing tools for C09 document search and C10 document Markdown reading."""
import re

from eureka.integrations.dingtalk.dws_docs import MAX_DOC_KEYWORD
from eureka.tools.gateway_documents import DOC_READ_TOOL, DOC_SEARCH_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal

DOC_SEARCH_FUNCTION = "search_my_docs"
DOC_READ_FUNCTION = "read_my_doc_content"

_ALLOWED_DOC_SEARCH_KEYS = frozenset({"keyword", "extensions"})
_ALLOWED_DOC_READ_KEYS = frozenset({"query"})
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

    return ToolProposal(DOC_SEARCH_TOOL, doc_query=keyword, doc_extensions=tuple(extensions))


def _parse_doc_read_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments.keys()) != _ALLOWED_DOC_READ_KEYS:
        raise ValueError("unexpected document read arguments")
    raw_q = arguments.get("query")
    if not isinstance(raw_q, str):
        raise ValueError("invalid document read query")
    cleaned = _strip_doc_quotes(raw_q)
    if not cleaned or len(cleaned) > MAX_DOC_KEYWORD or not all(ch.isprintable() for ch in cleaned):
        raise ValueError("invalid document read query")
    return ToolProposal(DOC_READ_TOOL, doc_query=cleaned)


DOC_SEARCH = ModelTool(
    DOC_SEARCH_FUNCTION,
    DOC_SEARCH_TOOL,
    "Search or list DingTalk documents and files visible to the current requester (C09), e.g. "
    "'帮我找一下算力方案文档', '搜一下周报模板', '我最近看过哪些文档', '查一下我可见的多维表'. "
    "Omit `keyword` when the user asks to list recent or all accessible documents without a specific topic. "
    "Use this when the user wants to FIND or LIST documents; if the user explicitly asks to READ or VIEW "
    "the content of a specific document, call read_my_doc_content instead.",
    {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": (
                    f"OPTIONAL. Concise document title or content keyword (1-{MAX_DOC_KEYWORD} chars, "
                    "without surrounding quotes like 《》). Omit to list recent accessible documents."
                ),
            },
            "extensions": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "OPTIONAL. File extension filter (e.g. ['adoc'] for online docs, ['able'] for AI tables, "
                    "['pdf'] for PDFs). ONLY set when the user explicitly requests a specific file type."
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
    "Locate a specific DingTalk online document by title or keyword and read its Markdown body (C10), e.g. "
    "'读一下《北辰方案》的内容', '帮我看看周报文档里写了什么', '打开项目评审纪要看正文'. "
    "Call this DIRECTLY (do NOT call search_my_docs first — the server searches, asks for clarification if "
    "multiple documents match, reports unsupported file types honestly, and reads the Markdown body).",
    {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    f"Required document title or distinctive keyword (1-{MAX_DOC_KEYWORD} chars, "
                    "without surrounding quotes like 《》)."
                ),
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_doc_read_args,
)
