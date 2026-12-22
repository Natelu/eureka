"""Model-facing tools for group discovery, message search and personal mentions."""
from dataclasses import replace
from datetime import date
import re
from typing import Literal

from eureka.integrations.dingtalk.dws_groups import MAX_GROUP_NAME
from eureka.integrations.dingtalk.dws_messages import (
    DEFAULT_MENTION_DAYS,
    MAX_MESSAGE_HISTORY_DAYS,
    MAX_SEARCH_DAYS,
    MAX_SEARCH_KEYWORD,
    MAX_SENDER_CHARS,
    MAX_UNREAD_CHAT_COUNT,
)
from eureka.tools.gateway_groups import GROUP_DETAIL_TOOL, GROUP_SEARCH_TOOL
from eureka.tools.gateway_messages import (
    GROUP_MESSAGES_TOOL,
    MESSAGE_SEARCH_TOOL,
    MY_MENTIONS_TOOL,
    UNREAD_CHATS_TOOL,
)
from eureka.tools.proposals import ModelTool, ToolProposal

_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_EXPLICIT_MESSAGE_TERM = re.compile(
    r'(?:包含|含有|关键词(?:为|是)?\s*[:：]?|containing\b|keyword\s*[:=])\s*'
    r'(?:「([^」]+)」|『([^』]+)』|“([^”]+)”|"([^"]+)")',
    re.IGNORECASE,
)
GROUP_DETAIL_FUNCTION = "read_group_detail"
GROUP_MESSAGES_FUNCTION = "read_group_messages"
MESSAGE_SEARCH_FUNCTION = "search_group_messages"
MY_MENTIONS_FUNCTION = "list_my_mentions"
UNREAD_CHATS_FUNCTION = "list_unread_chats"
CHAT_INBOX_FUNCTION = "check_my_chat_inbox"
CHAT_INBOX_TOOL = "workplace.messages.check_inbox"
_ALLOWED_UNREAD_CHATS_KEYS = frozenset({"count", "exclude_muted"})
_ALLOWED_CHAT_INBOX_KEYS = frozenset({"kind", "group_name", "start_date", "end_date", "count", "exclude_muted"})
_MESSAGE_SCOPE_PROPERTIES = {
    "group_name": {
        "type": "string",
        "description": f"Optional internal group name or keyword (1-{MAX_GROUP_NAME} characters). Omit for all visible chats.",
    },
    "start_date": {
        "type": "string",
        "description": f"Optional inclusive Beijing start date YYYY-MM-DD, within {MAX_SEARCH_DAYS} days of end_date.",
    },
    "end_date": {"type": "string", "description": "Optional inclusive Beijing end date YYYY-MM-DD."},
}

GROUP_MESSAGE_LABELS = ModelTool(
    "report_group_message_labels", "summary.group_message_labels",
    "Report evidence indexes and labels supported by the provided excerpts.",
    {"type": "object", "properties": {"labels": {"type": "array"}},
     "required": ["labels"], "additionalProperties": False},
)


def is_group_reference(value: str) -> bool:
    return len(value) == 12 and value.startswith("G-") and all(c in "0123456789abcdef" for c in value[2:])


def _parse_group_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset({"name", "include_details"}) or "name" not in arguments:
        raise ValueError("unexpected group search arguments")
    name = arguments["name"]
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= MAX_GROUP_NAME:
        raise ValueError("invalid group search name")
    if is_group_reference(name.strip()):
        raise ValueError("use a verified group context_ref instead of a directory search")
    include_details = arguments.get("include_details", False)
    if include_details is None:
        include_details = False
    if type(include_details) is not bool:
        raise ValueError("invalid include_details flag")
    tool_id = GROUP_DETAIL_TOOL if include_details else GROUP_SEARCH_TOOL
    return ToolProposal(tool_id, group_query=name.strip())


def _parse_group_detail_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or arguments.keys() != {"group_name"}:
        raise ValueError("unexpected group detail arguments")
    name = arguments["group_name"]
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= MAX_GROUP_NAME:
        raise ValueError("invalid group_name")
    return ToolProposal(GROUP_DETAIL_TOOL, group_query=name.strip())


def _parse_group_messages_args(arguments, *, bound_group: bool = False) -> ToolProposal:
    allowed = {"start_date", "end_date", "summarize"} if bound_group else {"group_name", "start_date", "end_date", "summarize"}
    required = {"start_date", "end_date"} if bound_group else {"group_name", "start_date", "end_date"}
    if not isinstance(arguments, dict) or not arguments.keys() <= allowed or not required <= arguments.keys():
        raise ValueError("unexpected group messages arguments")
    group_name: str | None = None
    if not bound_group:
        name = arguments["group_name"]
        if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= MAX_GROUP_NAME:
            raise ValueError("invalid group_name")
        group_name = name.strip()
    start_raw, end_raw = arguments["start_date"], arguments["end_date"]
    if (not isinstance(start_raw, str) or not isinstance(end_raw, str)
            or not _DATE_TEXT.fullmatch(start_raw) or not _DATE_TEXT.fullmatch(end_raw)):
        raise ValueError("invalid group messages date format")
    start_day, end_day = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
    if (not 2000 <= start_day.year <= 2100 or not 2000 <= end_day.year <= 2100
            or start_day > end_day or (end_day - start_day).days >= MAX_MESSAGE_HISTORY_DAYS):
        raise ValueError("group messages date range out of bounds")
    summarize = arguments.get("summarize", False)
    if summarize is None:
        summarize = False
    if type(summarize) is not bool:
        raise ValueError("invalid summarize flag")
    return ToolProposal(
        GROUP_MESSAGES_TOOL,
        start_date=start_day,
        end_date=end_day,
        group_query=group_name,
        group_summarize=summarize,
    )


def _parse_bound_group_messages_args(arguments) -> ToolProposal:
    return _parse_group_messages_args(arguments, bound_group=True)


def _parse_bound_group_detail_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or arguments != {}:
        raise ValueError("unexpected bound group detail arguments")
    return ToolProposal(GROUP_DETAIL_TOOL)


def _parse_bound_message_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or "group_name" in arguments:
        raise ValueError("bound message search cannot specify group_name")
    return _parse_message_search_args(arguments, mentions_only=False)


def _parse_message_search_args(arguments, *, mentions_only=False) -> ToolProposal:
    allowed_keys = _MESSAGE_SCOPE_PROPERTIES.keys()
    if not mentions_only:
        allowed_keys = allowed_keys | {"keyword", "sender_name"}
    if not isinstance(arguments, dict) or not arguments.keys() <= allowed_keys:
        raise ValueError("unexpected message search arguments")
    keyword = None
    if not mentions_only:
        raw_kw = arguments.get("keyword")
        if (not isinstance(raw_kw, str) or not raw_kw.strip()
                or len(raw_kw.strip()) > MAX_SEARCH_KEYWORD or not raw_kw.strip().isprintable()):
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
        if not group_query and keyword == "的":
            raise ValueError("sender search requires a topic, not a private chat history placeholder")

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
        MY_MENTIONS_TOOL if mentions_only else MESSAGE_SEARCH_TOOL,
        start_date=start_day,
        end_date=end_day,
        group_query=group_query,
        message_keyword=keyword,
        message_sender=sender_name,
    )


def _parse_mentions_args(arguments) -> ToolProposal:
    return _parse_message_search_args(arguments, mentions_only=True)


def bind_explicit_message_keyword(proposal, question):
    """Bind quoted text-match operands separately from the inferred topic."""
    if proposal.tool_id != MESSAGE_SEARCH_TOOL or (proposal.context_ref or "").startswith("M-"):
        return proposal
    terms = tuple(dict.fromkeys(
        next(term for term in match.groups() if term is not None).strip()
        for match in _EXPLICIT_MESSAGE_TERM.finditer(question)
    ))
    if any(not term or len(term) > MAX_SEARCH_KEYWORD or not term.isprintable() for term in terms):
        raise ValueError("invalid explicit message keyword")
    if not terms:
        return proposal
    if len(terms) > 1:
        if proposal.message_keyword not in terms:
            raise ValueError("message search must use one of the specified keywords")
        return proposal
    term, = terms
    return replace(proposal, message_keyword=term)


def _parse_unread_chats_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not arguments.keys() <= _ALLOWED_UNREAD_CHATS_KEYS:
        raise ValueError("unexpected unread chats arguments")
    count = arguments.get("count")
    if count is not None and (type(count) is not int or not 1 <= count <= MAX_UNREAD_CHAT_COUNT):
        raise ValueError("invalid unread chats count")
    exclude_muted = arguments.get("exclude_muted", False)
    if exclude_muted is None:
        exclude_muted = False
    if type(exclude_muted) is not bool:
        raise ValueError("invalid unread chats exclude_muted")
    return ToolProposal(
        UNREAD_CHATS_TOOL,
        unread_count=count,
        unread_exclude_muted=exclude_muted,
    )


def _parse_chat_inbox_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not arguments.keys() <= _ALLOWED_CHAT_INBOX_KEYS:
        raise ValueError("unexpected chat inbox arguments")
    kind = arguments.get("kind")
    rest = {k: v for k, v in arguments.items() if k != "kind"}
    if kind == "mentions":
        return _parse_mentions_args(rest)
    if kind == "unread":
        return _parse_unread_chats_args(rest)
    raise ValueError("invalid chat inbox kind")


GROUP_SEARCH = ModelTool(
    "search_visible_groups",
    GROUP_SEARCH_TOOL,
    "Find an internal DingTalk group by name for the current requester, e.g. '帮我找项目评审群' or '找群：测试团队'. "
    "ALSO call this FIRST whenever the user wants to summarize, review, or read a named group's recent/historical "
    "messages over a time range without a specific search keyword (e.g. '总结下测试群这周的内容', "
    "'测试群昨天聊了什么', '看看项目群最近3天的消息') — once the group is resolved, group history reading is unlocked in the next step. "
    "Set include_details=true ONLY when the user asks for group details, owner, or member list "
    "(e.g. '机器人测试群有哪些人', '查一下项目群的群主和成员'). "
    "Use only the group name or name keyword, not message content. For searching messages by a specific topic/keyword "
    "or checking inbox updates, use search_group_messages or check_my_chat_inbox instead if available.",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": f"Group name or keyword, 1–{MAX_GROUP_NAME} characters."},
            "include_details": {
                "type": "boolean",
                "description": "OPTIONAL. Set true ONLY to inspect group metadata (owner, count) and member list; otherwise omit.",
            },
        },
        "required": ["name"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_group_search_args,
)

GROUP_DETAIL = ModelTool(
    GROUP_DETAIL_FUNCTION,
    GROUP_DETAIL_TOOL,
    "Read metadata (title, owner, member count, creation time) and the member list (names and group roles) "
    "of a specific internal DingTalk group visible to the requester, e.g. '机器人测试群有哪些人', '查一下项目评审群的群主和群成员'.",
    {
        "type": "object",
        "properties": {
            "group_name": {
                "type": "string",
                "description": f"Target internal group name or keyword, 1–{MAX_GROUP_NAME} characters.",
            },
        },
        "required": ["group_name"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_group_detail_args,
)

GROUP_MESSAGES = ModelTool(
    GROUP_MESSAGES_FUNCTION,
    GROUP_MESSAGES_TOOL,
    "Read historical chat messages from a specific DingTalk internal group that the requester belongs to, "
    f"for an inclusive Beijing date range (YYYY-MM-DD, up to {MAX_MESSAGE_HISTORY_DAYS} days), e.g. "
    "'看看机器人测试群今天的消息', '读取项目评审群昨天的聊天记录', '查看测试群最近3天的历史消息'. "
    "If the user does not specify a date, default to today (start_date == end_date == today). "
    "Set summarize=true when the user wants a summary/recap ('总结/概括/梳理/聊了什么') instead of raw message lines. "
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
            "summarize": {
                "type": "boolean",
                "description": "OPTIONAL. Set true when the user wants a summary/recap of the discussion; false/omit for raw history.",
            },
        },
        "required": ["group_name", "start_date", "end_date"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_group_messages_args,
)

BOUND_GROUP_MESSAGES = ModelTool(
    GROUP_MESSAGES_FUNCTION,
    GROUP_MESSAGES_TOOL,
    "Read or summarize historical chat messages from the ALREADY VERIFIED group in this conversation/step, "
    f"for an inclusive Beijing date range (YYYY-MM-DD, up to {MAX_MESSAGE_HISTORY_DAYS} days). "
    "The server already binds the verified group ID; do NOT pass group_name. "
    "Set summarize=true when the user asks to summarize/recap ('总结/概括/梳理/聊了什么/这周的内容'), "
    "or false/omit when they ask to list raw messages. If the user only wanted to find the group itself, call no tool.",
    {
        "type": "object",
        "properties": {
            "start_date": {
                "type": "string",
                "description": "Inclusive start date YYYY-MM-DD (Asia/Shanghai).",
            },
            "end_date": {
                "type": "string",
                "description": "Inclusive end date YYYY-MM-DD (Asia/Shanghai).",
            },
            "summarize": {
                "type": "boolean",
                "description": "Set true to summarize/recap the discussion; false/omit to list raw message history.",
            },
        },
        "required": ["start_date", "end_date"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_bound_group_messages_args,
)

BOUND_GROUP_DETAIL = ModelTool(
    GROUP_DETAIL_FUNCTION,
    GROUP_DETAIL_TOOL,
    "Read metadata (title, owner, member count) and the member list of the ALREADY VERIFIED group.",
    {"type": "object", "properties": {}, "additionalProperties": False},
    strict=False,
    parse_arguments=_parse_bound_group_detail_args,
)

BOUND_MESSAGE_SEARCH = ModelTool(
    MESSAGE_SEARCH_FUNCTION,
    MESSAGE_SEARCH_TOOL,
    "Search messages by keyword strictly inside the ALREADY VERIFIED group (server pins group ID). "
    "Preserve an explicitly specified keyword verbatim.",
    {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": f"Required concise search keyword (1-{MAX_SEARCH_KEYWORD} chars).",
            },
            "sender_name": {
                "type": "string",
                "description": f"OPTIONAL. Sender's name (1-{MAX_SENDER_CHARS} chars).",
            },
            "start_date": _MESSAGE_SCOPE_PROPERTIES["start_date"],
            "end_date": _MESSAGE_SCOPE_PROPERTIES["end_date"],
        },
        "required": ["keyword"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_bound_message_search_args,
)

MESSAGE_SEARCH = ModelTool(
    MESSAGE_SEARCH_FUNCTION,
    MESSAGE_SEARCH_TOOL,
    "Locate specific DingTalk chat messages by keyword across the requester's visible conversations "
    "(optionally scoped to a specific internal group by `group_name`, filtered by `sender_name`, and/or bounded by "
    f"Beijing dates up to {MAX_SEARCH_DAYS} days; defaults to the recent 14 days when dates are omitted). "
    "Use whenever the user asks to find, locate, or search chat/group messages about a topic, keyword, link, "
    "decision, or someone's remark (e.g. '上周谁在项目群发过算力方案', '找一下张三昨天发的回调地址', '搜一下测试群关于部署的消息'). "
    "A sender filter is one-way, never a private conversation. For a request to summarize an entire "
    "one-to-one chat, explain the limitation and ask for a concrete topic, never invent a keyword. "
    "Preserve an explicitly specified keyword verbatim. Otherwise extract a concise, distinctive topic (2-12 chars). "
    "OMIT group_name, sender_name, start_date, and end_date "
    "unless the user explicitly mentions them.",
    {
        "type": "object",
        "properties": {
            **_MESSAGE_SCOPE_PROPERTIES,
            "keyword": {
                "type": "string",
                "description": f"Required concise search keyword or phrase (1-{MAX_SEARCH_KEYWORD} chars, e.g. '算力方案', '回调地址', '部署').",
            },
            "sender_name": {
                "type": "string",
                "description": f"OPTIONAL. Sender's name (1-{MAX_SENDER_CHARS} chars) ONLY if the user specifies who sent the message; otherwise omit.",
            },
        },
        "required": ["keyword"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_message_search_args,
)


MY_MENTIONS = ModelTool(
    MY_MENTIONS_FUNCTION,
    MY_MENTIONS_TOOL,
    "List messages with an actual DingTalk @mention of the current requester, e.g. '今天谁@了我' or "
    "'查一下测试群上周@我的消息'. Only the requester is the target. Use the group or dates only if specified. "
    f"When omitted, search visible conversations over the last {DEFAULT_MENTION_DAYS} Beijing calendar days, including today. "
    "For a single day pass the same date in both fields. This is not an unread filter or general keyword search.",
    {"type": "object", "properties": _MESSAGE_SCOPE_PROPERTIES, "additionalProperties": False},
    strict=False,
    parse_arguments=_parse_mentions_args,
)


UNREAD_CHATS = ModelTool(
    UNREAD_CHATS_FUNCTION,
    UNREAD_CHATS_TOOL,
    "List the current requester's DingTalk conversations (groups and direct chats) that currently have unread "
    "messages, e.g. '我有哪些未读消息', '看看未读会话', '排除免打扰，有哪些未读群聊'. "
    "Read-only: never marks any conversation read or unread. Returns unread conversation list (not message bodies "
    "or @me mentions; use list_my_mentions for @mentions and search_group_messages for keyword search).",
    {
        "type": "object",
        "properties": {
            "count": {
                "type": "integer",
                "description": f"OPTIONAL. Maximum number of unread conversations to return (1-{MAX_UNREAD_CHAT_COUNT}). Omit for server default.",
            },
            "exclude_muted": {
                "type": "boolean",
                "description": "OPTIONAL. Set true ONLY when the user explicitly asks to exclude muted/do-not-disturb chats.",
            },
        },
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_unread_chats_args,
)


CHAT_INBOX = ModelTool(
    CHAT_INBOX_FUNCTION,
    CHAT_INBOX_TOOL,
    "Read-only chat inbox check for the current requester. "
    "Use kind='mentions' for messages that actually @mention the requester (e.g. '今天谁@了我', '测试群上周@我的消息'; "
    f"optional group_name/start_date/end_date, defaults to last {DEFAULT_MENTION_DAYS} Beijing days; never infer @mentions of others). "
    "Use kind='unread' to list conversations with unread messages (e.g. '我有哪些未读消息', '排除免打扰查未读群聊'; "
    "optional count/exclude_muted; never marks chats read). "
    "For keyword search across chat content (including literal '@'), use search_group_messages instead.",
    {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["mentions", "unread"],
                "description": "'mentions' for @me messages, or 'unread' for unread conversations.",
            },
            **_MESSAGE_SCOPE_PROPERTIES,
            "count": {
                "type": "integer",
                "description": f"OPTIONAL (kind='unread' only). Max unread conversations to return (1-{MAX_UNREAD_CHAT_COUNT}).",
            },
            "exclude_muted": {
                "type": "boolean",
                "description": "OPTIONAL (kind='unread' only). Set true ONLY if explicitly excluding muted/do-not-disturb chats.",
            },
        },
        "required": ["kind"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_chat_inbox_args,
)
