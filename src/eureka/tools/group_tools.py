"""Model-facing tool for the standalone C06 group discovery request."""
from eureka.integrations.dingtalk.dws_groups import MAX_GROUP_NAME
from eureka.tools.gateway_groups import GROUP_SEARCH_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal


def _parse_group_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or arguments.keys() != {"name"}:
        raise ValueError("unexpected group search arguments")
    name = arguments["name"]
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= MAX_GROUP_NAME:
        raise ValueError("invalid group search name")
    return ToolProposal(GROUP_SEARCH_TOOL, group_query=name.strip())


GROUP_SEARCH = ModelTool(
    "search_visible_groups",
    GROUP_SEARCH_TOOL,
    "Find an internal DingTalk group by name for the current requester, e.g. '帮我找项目评审群'. "
    "Use only the group name or name keyword, not message content. For requests about messages or history, "
    "this tool does not fulfill the request.",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": f"Group name or keyword, 1–{MAX_GROUP_NAME} characters."}},
        "required": ["name"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_group_search_args,
)
