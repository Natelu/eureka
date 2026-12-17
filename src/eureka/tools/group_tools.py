"""Model-facing tools for C06 group discovery and C07 historical group message reading."""
from dataclasses import replace
from datetime import date
import re
from typing import Literal

from eureka.integrations.dingtalk.dws_groups import MAX_GROUP_NAME
from eureka.integrations.dingtalk.dws_messages import (
    MAX_MESSAGE_HISTORY_DAYS,
    MAX_SEARCH_DAYS,
    MAX_SEARCH_KEYWORD,
    MAX_SENDER_CHARS,
)
from eureka.tools.gateway_groups import GROUP_SEARCH_TOOL
from eureka.tools.gateway_messages import GROUP_MESSAGES_TOOL, MESSAGE_SEARCH_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal

_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
GROUP_MESSAGES_FUNCTION = "read_group_messages"
MESSAGE_SEARCH_FUNCTION = "search_group_messages"
_ALLOWED_MESSAGE_SEARCH_KEYS = frozenset({"keyword", "group_name", "sender_name", "start_date", "end_date"})

GROUP_MESSAGE_LABELS = ModelTool(
    "report_group_message_labels", "summary.group_message_labels",
    "Report evidence indexes and labels supported by the provided excerpts.",
    {"type": "object", "properties": {"labels": {"type": "array"}},
     "required": ["labels"], "additionalProperties": False},
)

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


def _parse_message_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(_ALLOWED_MESSAGE_SEARCH_KEYS):
        raise ValueError("unexpected message search arguments")
    raw_kw = arguments.get("keyword")
    if (not isinstance(raw_kw, str) or not raw_kw.strip()
            or len(raw_kw.strip()) > MAX_SEARCH_KEYWORD or not all(ch.isprintable() for ch in raw_kw.strip())):
        raise ValueError("invalid message search keyword")
    keyword = raw_kw.strip()

    group_query: str | None = None
    if arguments.get("group_name") not in (None, ""):
        raw_g = arguments["group_name"]
        if (not isinstance(raw_g, str) or not raw_g.strip()
                or len(raw_g.strip()) > MAX_GROUP_NAME or not all(ch.isprintable() for ch in raw_g.strip())):
            raise ValueError("invalid group_name")
        group_query = raw_g.strip()

    sender_name: str | None = None
    if arguments.get("sender_name") not in (None, ""):
        raw_s = arguments["sender_name"]
        if (not isinstance(raw_s, str) or not raw_s.strip()
                or len(raw_s.strip()) > MAX_SENDER_CHARS or not all(ch.isprintable() for ch in raw_s.strip())):
            raise ValueError("invalid sender_name")
        sender_name = raw_s.strip()

    start_day: date | None = None
    end_day: date | None = None
    start_raw = arguments.get("start_date")
    end_raw = arguments.get("end_date")
    if start_raw not in (None, ""):
        if not isinstance(start_raw, str) or not _DATE_TEXT.fullmatch(start_raw.strip()):
            raise ValueError("invalid message search start_date")
        start_day = date.fromisoformat(start_raw.strip())
        if not 2000 <= start_day.year <= 2100:
            raise ValueError("message search start_date out of bounds")
    if end_raw not in (None, ""):
        if not isinstance(end_raw, str) or not _DATE_TEXT.fullmatch(end_raw.strip()):
            raise ValueError("invalid message search end_date")
        end_day = date.fromisoformat(end_raw.strip())
        if not 2000 <= end_day.year <= 2100:
            raise ValueError("message search end_date out of bounds")
    if start_day is not None and end_day is not None:
        if start_day > end_day or (end_day - start_day).days >= MAX_SEARCH_DAYS:
            raise ValueError("message search date range out of bounds")

    return ToolProposal(
        MESSAGE_SEARCH_TOOL,
        start_date=start_day,
        end_date=end_day,
        group_query=group_query,
        message_keyword=keyword,
        message_sender=sender_name,
    )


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

MESSAGE_SEARCH = ModelTool(
    MESSAGE_SEARCH_FUNCTION,
    MESSAGE_SEARCH_TOOL,
    "Locate specific DingTalk chat messages by keyword across the requester's visible conversations "
    "(optionally scoped to a specific internal group by `group_name`, filtered by `sender_name`, and/or bounded by "
    f"Beijing dates up to {MAX_SEARCH_DAYS} days; defaults to the recent 14 days when dates are omitted). "
    "Use whenever the user asks to find, locate, or search chat/group messages about a topic, keyword, link, "
    "decision, or someone's remark (e.g. '上周谁在项目群发过算力方案', '找一下张三昨天发的回调地址', '搜一下测试群关于部署的消息'). "
    "Extract a concise, distinctive keyword (2-12 chars); OMIT group_name, sender_name, start_date, and end_date "
    "unless the user explicitly mentions them.",
    {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": f"Required concise search keyword or phrase (1-{MAX_SEARCH_KEYWORD} chars, e.g. '算力方案', '回调地址', '部署').",
            },
            "group_name": {
                "type": "string",
                "description": f"OPTIONAL. Target internal group name or keyword (1-{MAX_GROUP_NAME} chars) ONLY if the user specifies a group; omit to search all visible chats.",
            },
            "sender_name": {
                "type": "string",
                "description": f"OPTIONAL. Sender's name (1-{MAX_SENDER_CHARS} chars) ONLY if the user specifies who sent the message; otherwise omit.",
            },
            "start_date": {
                "type": "string",
                "description": f"OPTIONAL. Inclusive Beijing start date YYYY-MM-DD (within {MAX_SEARCH_DAYS} days of end_date); omit to default to recent 14 days.",
            },
            "end_date": {
                "type": "string",
                "description": "OPTIONAL. Inclusive Beijing end date YYYY-MM-DD; omit to default to today.",
            },
        },
        "required": ["keyword"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_message_search_args,
)


def _scoped_search(description: str, *, reference=False) -> ModelTool:
    """Bind the narrow parser to the advertised schema, including on checkpoint replay."""
    keyword = ({"type": "string", "enum": ["decision-reference"]} if reference else
               MESSAGE_SEARCH.parameters["properties"]["keyword"])

    def parse(arguments):
        if not isinstance(arguments, dict) or arguments.keys() != {"keyword"}:
            raise ValueError("follow-up requires only a keyword")
        if reference and arguments["keyword"] != "decision-reference":
            raise ValueError("expected server-held reference")
        return _parse_message_search_args(arguments)

    return ModelTool(
        MESSAGE_SEARCH.name, MESSAGE_SEARCH.tool_id, description,
        {"type": "object", "properties": {"keyword": keyword},
         "required": ["keyword"], "additionalProperties": False}, parse,
    )


SCOPED_SEARCH = _scoped_search("Search again within the scope already verified by the server.")
REFERENCE_SEARCH = _scoped_search(SCOPED_SEARCH.description, reference=True)
COMPOSED_SEARCH = _scoped_search("Try a different keyword in the already verified group, date, and sender scope.")


def group_label_contract(count: int) -> ModelTool:
    """Label indices are limited to the excerpts in this step."""
    keys = set(range(1, count + 1))
    labels = ("decision", "dissent", "action")

    def parse_labels(data):
        if not isinstance(data, dict) or data.keys() != {"labels"} or not isinstance(data["labels"], list):
            raise ValueError("invalid group message labels")
        remaining = keys.copy()
        entries = []
        for item in data["labels"]:
            if not isinstance(item, dict) or item.keys() != {"index", "label"}:
                raise ValueError("invalid group message label")
            index, label = item["index"], item["label"]
            if type(index) is not int or index not in remaining or label not in labels:
                raise ValueError("invalid or repeated group message label")
            remaining.remove(index)
            entries.append((index, label))
        return ToolProposal(GROUP_MESSAGE_LABELS.tool_id, message_labels=tuple(entries))

    return replace(
        GROUP_MESSAGE_LABELS,
        parameters={"type": "object", "properties": {"labels": {
            "type": "array", "items": {"type": "object", "properties": {
                "index": {"type": "integer", "enum": sorted(keys)},
                "label": {"type": "string", "enum": list(labels)},
            }, "required": ["index", "label"], "additionalProperties": False},
        }}, "required": ["labels"], "additionalProperties": False},
        parse_arguments=parse_labels,
    )
