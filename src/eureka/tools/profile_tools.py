"""Model-facing tools for directory self-check and organization colleague search."""

from eureka.tools.gateway import CONTACT_SEARCH_TOOL, SELF_PROFILE_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.workplace.query import name_key

CONTACT_SEARCH_FUNCTION = "search_org_contacts"


def _parse_contact_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments.keys()) != {"name"}:
        raise ValueError("unexpected contact search arguments")
    raw_name = arguments["name"]
    if not isinstance(raw_name, str) or "\n" in raw_name or "\r" in raw_name:
        raise ValueError("invalid contact search name")
    cleaned = raw_name.strip()
    if not cleaned or len(cleaned) > 60 or not name_key(cleaned):
        raise ValueError("invalid contact search name")
    return ToolProposal(CONTACT_SEARCH_TOOL, contact_query=cleaned)


SELF_PROFILE = ModelTool(
    "check_my_directory_permission",
    SELF_PROFILE_TOOL,
    "Verify access to the current employee's own directory data",
    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
)

CONTACT_SEARCH = ModelTool(
    CONTACT_SEARCH_FUNCTION,
    CONTACT_SEARCH_TOOL,
    "Search colleagues in the requester's current DingTalk organization directory by name "
    "(e.g. '帮我找李明', '找一下王芳', '查一下张伟在哪个部门'). "
    "Pass only the colleague's name or search keyword in `name`.",
    {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Colleague's name or keyword to look up in the organization directory (1-60 chars).",
            },
        },
        "required": ["name"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_contact_search_args,
)
