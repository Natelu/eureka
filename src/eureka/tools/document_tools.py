"""Model-facing delegated document read contracts for bounded R3 composition."""
from eureka.tools.proposals import ModelTool, ToolProposal

DOCUMENT_SEARCH_TOOL = "workplace.document.search"
DOCUMENT_CONTENT_TOOL = "workplace.document.read_content"


def _parse(arguments):
    if not isinstance(arguments, dict) or set(arguments) != {"keyword"}:
        raise ValueError("invalid document search arguments")
    keyword = arguments["keyword"]
    if not isinstance(keyword, str) or not keyword.strip() or not keyword.isprintable() or len(keyword.encode()) > 256:
        raise ValueError("invalid document keyword")
    return ToolProposal(DOCUMENT_SEARCH_TOOL, document_keyword=keyword.strip())


DOCUMENT_SEARCH = ModelTool(
    "search_workspace_documents", DOCUMENT_SEARCH_TOOL,
    "Find visible DingTalk documents by keyword using the requester's delegated permissions. "
    "Use a short title or topic, not a URL, workspace identifier, or employee identity.",
    {"type": "object", "properties": {"keyword": {"type": "string"}},
     "required": ["keyword"], "additionalProperties": False},
    parse_arguments=_parse,
)


def _parse_content(arguments):
    if not isinstance(arguments, dict) or arguments.keys() != {"node_id"}:
        raise ValueError("invalid document content arguments")
    node = arguments["node_id"]
    if (not isinstance(node, str) or not 1 <= len(node) <= 512 or node in {".", ".."}
            or not node.isprintable() or any(ch.isspace() for ch in node)):
        raise ValueError("invalid document node")
    return ToolProposal(DOCUMENT_CONTENT_TOOL, document_node=node)


DOCUMENT_CONTENT = ModelTool(
    "read_workspace_document_content", DOCUMENT_CONTENT_TOOL,
    "Read the exact document already selected from a verified private reply.",
    {"type": "object", "properties": {"node_id": {"type": "string"}},
     "required": ["node_id"], "additionalProperties": False},
    parse_arguments=_parse_content,
)


def _parse_excerpt_conflict(arguments):
    if not isinstance(arguments, dict) or arguments.keys() != {"left_quote", "right_quote"}:
        raise ValueError("invalid source comparison")
    quotes = arguments["left_quote"], arguments["right_quote"]
    if any(not isinstance(quote, str) or not quote.strip() or len(quote) > 120 or not quote.isprintable()
           for quote in quotes):
        raise ValueError("invalid comparison excerpts")
    if quotes[0] == quotes[1]:
        raise ValueError("comparison requires distinct excerpts")
    return ToolProposal(REPORT_EXCERPT_CONFLICT_TOOL, conflicting_excerpts=quotes)


REPORT_EXCERPT_CONFLICT_TOOL = "agent.evidence.report_conflict"
REPORT_EXCERPT_CONFLICT = ModelTool(
    "report_evidence_conflict", REPORT_EXCERPT_CONFLICT_TOOL,
    "Report two exact quotes that state incompatible answers about the same entity and scope. "
    "This reports a finding and does not execute an external tool.",
    {"type": "object", "properties": {
        "left_quote": {"type": "string"}, "right_quote": {"type": "string"},
    }, "required": ["left_quote", "right_quote"], "additionalProperties": False},
    parse_arguments=_parse_excerpt_conflict,
)
