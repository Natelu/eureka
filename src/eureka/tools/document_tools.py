"""Model-facing delegated search of the configured DingTalk knowledge base."""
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
    "Find documents by keyword in the requester's configured DingTalk knowledge base. "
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
