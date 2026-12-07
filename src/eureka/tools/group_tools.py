"""Model-facing tool for the standalone C06 group discovery request."""
import re
from typing import Literal

from eureka.integrations.dingtalk.dws_groups import MAX_GROUP_NAME
from eureka.tools.gateway_groups import GROUP_SEARCH_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal


_LOOKUP = re.compile(r"(?:请\s*)?(?:帮我\s*)?(?:查找|搜索|找(?:一下|下)?|搜(?:一下|下)?)\s*(.+)")
_PERSON_LABEL = re.compile(r"(?:同事|联系人|人名|员工|人员|人)[\s：:]+")
_GROUP_LABEL = re.compile(r"群(?:聊|组)?[\s：:]+")


def direct_lookup_kind(question: str) -> Literal["person", "group"] | None:
    """Resolve explicit lookup types before applying group-name hints."""
    match = _LOOKUP.fullmatch(question.strip().rstrip("。？?！!").strip())
    if match is None:
        return None
    target = match[1].strip()
    if _PERSON_LABEL.match(target):
        return "person"
    if _GROUP_LABEL.match(target):
        return "group"

    target = target.strip("「」『』“”\"《》")
    if target.endswith(("的消息", "聊天记录", "历史记录", "负责人", "的同事", "的成员", "群主", "群成员")):
        return None
    if target.endswith(("群聊", "群组", "团队")) or (len(target) >= 4 and target.endswith("群")):
        return "group"
    return None


def is_group_lookup_request(question: str) -> bool:
    return direct_lookup_kind(question) == "group"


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
    "Find an internal DingTalk group by name for the current requester, e.g. '帮我找项目评审群' or '找群：测试团队'. "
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
