"""Model-facing delegated search of the configured DingTalk knowledge base."""
from eureka.tools.proposals import ModelTool, ToolProposal

DOCUMENT_SEARCH_TOOL = "workplace.document.search"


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
