"""Model-facing tools for C06 group discovery and C07 historical group message reading."""
from datetime import date
import re
from typing import Literal

from eureka.integrations.dingtalk.dws_groups import MAX_GROUP_NAME
from eureka.integrations.dingtalk.dws_messages import MAX_MESSAGE_HISTORY_DAYS
from eureka.tools.gateway_groups import GROUP_SEARCH_TOOL
from eureka.tools.gateway_messages import GROUP_MESSAGES_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal

_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
GROUP_MESSAGES_FUNCTION = "read_group_messages"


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


def _parse_group_messages_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or arguments.keys() != {"group_name", "start_date", "end_date"}:
        raise ValueError("unexpected group messages arguments")
    name = arguments["group_name"]
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= MAX_GROUP_NAME:
        raise ValueError("invalid group_name")
    start_raw, end_raw = arguments["start_date"], arguments["end_date"]
    if (not isinstance(start_raw, str) or not isinstance(end_raw, str)
            or not _DATE_TEXT.fullmatch(start_raw) or not _DATE_TEXT.fullmatch(end_raw)):
        raise ValueError("invalid group messages date format")
    start_day, end_day = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
    if (not 2000 <= start_day.year <= 2100 or not 2000 <= end_day.year <= 2100
            or start_day > end_day or (end_day - start_day).days >= MAX_MESSAGE_HISTORY_DAYS):
        raise ValueError("group messages date range out of bounds")
    return ToolProposal(GROUP_MESSAGES_TOOL, start_date=start_day, end_date=end_day, group_query=name.strip())


GROUP_SEARCH = ModelTool(
    "search_visible_groups",
    GROUP_SEARCH_TOOL,
    "Find an internal DingTalk group by name for the current requester, e.g. '帮我找项目评审群' or '找群：测试团队'. "
    "Use only the group name or name keyword, not message content. For requests about messages or history, "
    "use read_group_messages instead if available.",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": f"Group name or keyword, 1–{MAX_GROUP_NAME} characters."}},
        "required": ["name"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_group_search_args,
)

GROUP_MESSAGES = ModelTool(
    GROUP_MESSAGES_FUNCTION,
    GROUP_MESSAGES_TOOL,
    "Read historical chat messages from a specific DingTalk internal group that the requester belongs to, "
    f"for an inclusive Beijing date range (YYYY-MM-DD, up to {MAX_MESSAGE_HISTORY_DAYS} days), e.g. "
    "'看看机器人测试群今天的消息', '读取项目评审群昨天的聊天记录', '查看测试群最近3天的历史消息'. "
    "If the user does not specify a date, default to today (start_date == end_date == today). "
    "Do NOT call this to search for a group without reading messages (use search_visible_groups instead).",
    {
        "type": "object",
        "properties": {
            "group_name": {
                "type": "string",
                "description": f"Target internal group name or keyword, 1–{MAX_GROUP_NAME} characters.",
            },
            "start_date": {
                "type": "string",
                "description": "Inclusive start date YYYY-MM-DD (Asia/Shanghai).",
            },
            "end_date": {
                "type": "string",
                "description": "Inclusive end date YYYY-MM-DD (Asia/Shanghai).",
            },
        },
        "required": ["group_name", "start_date", "end_date"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_group_messages_args,
)
