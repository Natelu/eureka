"""Layer 1 deterministic guardrails and Layer 2 structured decision schemas for group chat."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
import re
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from eureka.tools.calendar_tools import ALLOWED_CALENDAR_PROPOSE_KEYS, CALENDAR_PROPOSE

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_SEARCH_KEYWORDS = 3
MAX_KEYWORD_CHARS = 64
MAX_SENDER_CHARS = 40
MAX_GROUP_SEARCH_DAYS = 30
MAX_GROUP_HISTORY_DAYS = 14

# ---------- Layer 1 deterministic guardrails (protocol, commands, PII/compliance redlines) ----------

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
RESUME = re.compile(r"(?:/continue|继续处理)(?:\s+([a-fA-F0-9-]{36}))?")
SENSITIVE = re.compile(
    r"(身份证|银行账号|银行卡号|社保账号|手机号码|手机号|家庭住址|工资|薪资|薪酬|薪水|绩效|体检|病历|"
    r"个人授权|我的(?:日程|待办|文档|邮件|未读)|(?<!\d)1[3-9]\d{9}(?!\d)|"
    r"(?<!\d)\d{17}[\dXx](?!\d)|[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})",
    re.I,
)
# Used ONLY when Layer 1 SENSITIVE triggers in a group, to keep current-group queries bound to request.group in DM.
CURRENT_GROUP_REF = re.compile(r"(?:本群|这个群|当前群|这群|咱群|群里|群内|群中)")
_OTHER_GROUP_GUARD = re.compile(r"(?:其他群|别的群|另外(?:一个)?群)")
_PERSONAL_DATA_REQUEST = re.compile(
    r"我(?:今天|明天|后天|昨天|本周|下周|这周)?(?:的|有什么|有哪些)(?:日程|待办|文档|邮件|未读)"
)
_GROUP_SEARCH_PREFIX = re.compile(r"(?:帮我)?(?:搜(?:索)?|查(?:找)?|找)(?:一下)?\s*(?:本群|当前群|这个群)\s*(?:里)?")
_EXPLICIT_SEARCH_TOPIC = re.compile(r"\s*关于\s*(?P<keyword>[^。！？?!，,；;\n]+?)\s*的(?:消息|讨论|内容)[。！？?!]?")
_PRIVATE_REPLY_REQUEST = re.compile(r"私聊|单聊|私下|私信|仅发给我|只发给我|保密|机密")

GroupIntent = Literal[
    "quote",
    "history",
    "search",
    "group_detail",
    "group_meeting",
    "handoff_private",
]


@dataclass(frozen=True)
class GroupSearchSlots:
    """Validated structured search slots extracted from a natural-language group search query."""
    keywords: tuple[str, ...] = ()
    fallback_keyword: str | None = None
    sender_name: str | None = None
    msg_type: Literal["all", "file", "image", "link"] = "all"
    start_date: date | None = None
    end_date: date | None = None
    sort_by: Literal["relevance", "latest"] = "relevance"


@dataclass(frozen=True)
class GroupRouteDecision:
    """Validated Layer 2 structured routing decision for a group @mention request."""
    intent: GroupIntent
    search_slots: GroupSearchSlots | None = None
    start_date: date | None = None
    end_date: date | None = None
    calendar_request: str | None = None
    handoff_scope: Literal["current_group", "personal"] = "personal"


def _parse_optional_dates(arguments: dict, *, max_days: int) -> tuple[date | None, date | None]:
    start_day: date | None = None
    end_day: date | None = None
    raw_start = arguments.get("start_date")
    raw_end = arguments.get("end_date")
    if raw_start not in (None, ""):
        if not isinstance(raw_start, str) or not _DATE_RE.fullmatch(raw_start.strip()):
            raise ValueError("invalid start_date")
        start_day = date.fromisoformat(raw_start.strip())
        if not 2000 <= start_day.year <= 2100:
            raise ValueError("start_date out of bounds")
    if raw_end not in (None, ""):
        if not isinstance(raw_end, str) or not _DATE_RE.fullmatch(raw_end.strip()):
            raise ValueError("invalid end_date")
        end_day = date.fromisoformat(raw_end.strip())
        if not 2000 <= end_day.year <= 2100:
            raise ValueError("end_date out of bounds")
    if start_day is not None and end_day is not None:
        if start_day > end_day or (end_day - start_day).days >= max_days:
            raise ValueError("date range out of bounds")
    return start_day, end_day


def parse_group_search_slots(arguments: object) -> GroupSearchSlots:
    """Validate LLM-produced GroupSearchSlots, deduplicating fallback and rejecting empty filters."""
    if not isinstance(arguments, dict):
        raise ValueError("group search slots must be an object")
    allowed = {"keywords", "fallback_keyword", "sender_name", "msg_type", "start_date", "end_date", "sort_by"}
    if not set(arguments.keys()).issubset(allowed):
        raise ValueError("unexpected group search slot fields")

    raw_kws = arguments.get("keywords")
    if raw_kws is None:
        raw_kws = []
    if not isinstance(raw_kws, list) or len(raw_kws) > MAX_SEARCH_KEYWORDS:
        raise ValueError("invalid keywords list")
    keywords: list[str] = []
    seen_kw: set[str] = set()
    for item in raw_kws:
        if not isinstance(item, str):
            raise ValueError("invalid keyword item")
        cleaned = " ".join(item.split()).strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_KEYWORD_CHARS or not cleaned.isprintable():
            raise ValueError("invalid keyword text")
        cf = cleaned.casefold()
        if cf not in seen_kw:
            seen_kw.add(cf)
            keywords.append(cleaned)

    fallback: str | None = None
    raw_fb = arguments.get("fallback_keyword")
    if raw_fb not in (None, ""):
        if not isinstance(raw_fb, str):
            raise ValueError("invalid fallback_keyword")
        cleaned_fb = " ".join(raw_fb.split()).strip()
        if cleaned_fb:
            if len(cleaned_fb) > MAX_KEYWORD_CHARS or not cleaned_fb.isprintable():
                raise ValueError("invalid fallback_keyword")
            if cleaned_fb.casefold() not in seen_kw:
                fallback = cleaned_fb

    sender: str | None = None
    raw_sender = arguments.get("sender_name")
    if raw_sender not in (None, ""):
        if not isinstance(raw_sender, str):
            raise ValueError("invalid sender_name")
        cleaned_sender = " ".join(raw_sender.split()).strip()
        if cleaned_sender:
            if len(cleaned_sender) > MAX_SENDER_CHARS or not cleaned_sender.isprintable():
                raise ValueError("invalid sender_name")
            sender = cleaned_sender

    msg_type = arguments.get("msg_type", "all")
    if msg_type in (None, ""):
        msg_type = "all"
    if msg_type not in ("all", "file", "image", "link"):
        raise ValueError("invalid msg_type")

    sort_by = arguments.get("sort_by", "relevance")
    if sort_by in (None, ""):
        sort_by = "relevance"
    if sort_by not in ("relevance", "latest"):
        raise ValueError("invalid sort_by")

    start_day, end_day = _parse_optional_dates(arguments, max_days=MAX_GROUP_SEARCH_DAYS)

    if not keywords and not sender and msg_type == "all":
        raise ValueError("at least one filter (keywords, sender_name, or msg_type) is required")

    return GroupSearchSlots(
        keywords=tuple(keywords),
        fallback_keyword=fallback,
        sender_name=sender,
        msg_type=msg_type,
        start_date=start_day,
        end_date=end_day,
        sort_by=sort_by,
    )


def parse_group_route_decision(
    tool_name: str, arguments: object, *, has_quote: bool = False,
) -> GroupRouteDecision:
    """Validate a Layer 2 multi-tool Function Calling decision into a GroupRouteDecision."""
    if not isinstance(arguments, dict):
        raise ValueError("route decision arguments must be an object")

    if tool_name == "summarize_quote":
        if not has_quote:
            raise ValueError("summarize_quote is not allowed without callback quote metadata")
        if arguments != {}:
            raise ValueError("unexpected summarize_quote arguments")
        return GroupRouteDecision(intent="quote")

    if tool_name == "summarize_group_history":
        if not set(arguments.keys()).issubset({"start_date", "end_date"}):
            raise ValueError("unexpected summarize_group_history arguments")
        start_day, end_day = _parse_optional_dates(arguments, max_days=MAX_GROUP_HISTORY_DAYS)
        return GroupRouteDecision(intent="history", start_date=start_day, end_date=end_day)

    if tool_name == "search_group_messages":
        slots = parse_group_search_slots(arguments)
        return GroupRouteDecision(intent="search", search_slots=slots)

    if tool_name == "read_group_detail":
        if arguments != {}:
            raise ValueError("unexpected read_group_detail arguments")
        return GroupRouteDecision(intent="group_detail")

    if tool_name == "schedule_group_meeting":
        if not set(arguments.keys()).issubset(ALLOWED_CALENDAR_PROPOSE_KEYS):
            raise ValueError("unexpected schedule_group_meeting arguments")
        cleaned = {k: v for k, v in arguments.items() if v not in (None, "")}
        calendar_request: str | None = None
        has_timed = bool(cleaned.get("start_at") and cleaned.get("end_at"))
        has_all_day = bool(cleaned.get("is_all_day") and cleaned.get("start_date") and cleaned.get("end_date"))
        if cleaned.get("summary") and (has_timed or has_all_day):
            proposal = CALENDAR_PROPOSE.parse_arguments(cleaned)
            calendar_request = proposal.calendar_request
        return GroupRouteDecision(intent="group_meeting", calendar_request=calendar_request)

    if tool_name == "handoff_to_private":
        if set(arguments.keys()) != {"scope"}:
            raise ValueError("unexpected handoff_to_private arguments")
        scope = arguments.get("scope")
        if scope not in ("personal", "current_group"):
            raise ValueError("invalid handoff_to_private scope")
        return GroupRouteDecision(intent="handoff_private", handoff_scope=scope)

    raise ValueError(f"unknown group route tool: {tool_name}")


def this_week_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return Beijing Monday 00:00:00 of the current week through `now`."""
    current = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    monday = current.date() - timedelta(days=current.weekday())
    start = datetime.combine(monday, time.min, SHANGHAI)
    end = current if current > start else start + timedelta(seconds=1)
    return start, end


def resolve_date_window(
    start_date: date | None, end_date: date | None, *, now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Convert optional Beijing dates to a bounded [start, end] window (defaults to this week)."""
    current = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    if start_date is None and end_date is None:
        return this_week_window(current)
    start_day = start_date or end_date
    end_day = end_date or start_date
    start = datetime.combine(start_day, time.min, SHANGHAI)
    raw_end = datetime.combine(end_day + timedelta(days=1), time.min, SHANGHAI)
    end = min(raw_end, current)
    return start, end


def resolve_slot_window(slots: GroupSearchSlots, *, now: datetime | None = None) -> tuple[datetime, datetime]:
    """Convert optional slot dates to a bounded [start, end] Beijing window (defaults to this week)."""
    return resolve_date_window(slots.start_date, slots.end_date, now=now)


def references_current_group(question: str) -> bool:
    if not isinstance(question, str) or not question.strip():
        return False
    if _OTHER_GROUP_GUARD.search(question):
        return False
    return bool(CURRENT_GROUP_REF.search(question))


def explicit_group_search(question: str) -> GroupRouteDecision | None:
    if _OTHER_GROUP_GUARD.search(question) or _PRIVATE_REPLY_REQUEST.search(question):
        return None
    prefix = _GROUP_SEARCH_PREFIX.match(question)
    match = _EXPLICIT_SEARCH_TOPIC.fullmatch(question, prefix.end()) if prefix else None
    if match:
        keyword = " ".join(match["keyword"].strip(" 「」『』\"“”").split())
        if keyword and len(keyword) <= MAX_KEYWORD_CHARS and keyword.isprintable():
            return GroupRouteDecision("search", search_slots=GroupSearchSlots(keywords=(keyword,)))
    return None


@dataclass(frozen=True)
class GroupRequest:
    action: str
    group: str
    question: str = ""
    quote: str = ""
    message_id: str = ""
    quote_group: str = ""
    start: str = ""
    end: str = ""
    trigger_message_id: str = ""
    calendar_request: str = ""
    trigger_open_message_id: str = ""
    bot_user_ref: str | None = None

    def encode(self):
        return json.dumps(self.__dict__, ensure_ascii=False)

    @classmethod
    def decode(cls, data):
        raw = json.loads(data)
        return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})


def _extract_trigger_id(data: object) -> str:
    if not isinstance(data, dict):
        return ""
    return _identifier(data.get("msgId"))


def parse_group_request(command, data, group, *, now=None):
    """Layer 1 ingress guardrails: check empty, oversize, PII redlines, and extract protocol quote metadata."""
    del now  # Time windows are resolved in Layer 2/3, not by Layer 1 regexes.
    cleaned = command.strip()
    trigger_id = _extract_trigger_id(data)
    if not cleaned:
        return GroupRequest("help", group, trigger_message_id=trigger_id)
    if len(cleaned.encode()) > 2048:
        return GroupRequest("oversize", group, trigger_message_id=trigger_id)

    quoted = _quoted_message(data)
    q_text, q_id, q_group = quoted if quoted is not None else ("", "", "")

    action = "route"
    personal_data = bool(_PERSONAL_DATA_REQUEST.search(cleaned))
    if personal_data and not _GROUP_SEARCH_PREFIX.match(cleaned):
        action = "private"
    elif personal_data or SENSITIVE.search(cleaned):
        action = "bound_private" if references_current_group(cleaned) else "private"

    return GroupRequest(
        action, group, question=cleaned,
        quote=q_text, message_id=q_id, quote_group=q_group,
        trigger_message_id=trigger_id,
        trigger_open_message_id=_identifier(data.get("openMessageId")) if isinstance(data, dict) else "",
    )


def group_attendees_prompt(question: str = "") -> str:
    del question
    return (
        "目前需要明确参会人姓名，才能为这场会议生成确认卡。\n\n"
        "请在当前单聊中发送会议时间、主题和要邀请的同事姓名（多人用顿号分隔），"
        "例如：明天下午3点约张三、李四开交流会。"
    )


def _quoted_message(data):
    container = data.get("text") if isinstance(data.get("text"), dict) else {}
    if container.get("isReplyMsg") is not True:
        return None
    quote = container.get("repliedMsg")
    if not isinstance(quote, dict) or quote.get("msgType", "text") != "text":
        return None
    body = quote.get("content")
    if isinstance(body, str) and len(body.encode()) <= 16384:
        try:
            body = json.loads(body)
        except ValueError:
            body = None
    if isinstance(body, dict) and (body.get("isReplyMsg") or body.get("repliedMsg")):
        return None
    text = body.get("text") if isinstance(body, dict) else quote.get("text")
    text = text.strip()[:2500] if isinstance(text, str) else ""
    message_id = _identifier(quote.get("openMessageId") or quote.get("msgId"))
    group = _identifier(quote.get("openConversationId") or quote.get("conversationId"))
    return (text, message_id, group) if text or message_id else None


def _identifier(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() else ""


def parse_resume(command):
    match = RESUME.fullmatch(command)
    if match is None:
        return None
    try:
        return (UUID(match[1]) if match[1] else None,)
    except ValueError:
        return None
