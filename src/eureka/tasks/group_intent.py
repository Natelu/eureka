"""Layer 1 deterministic guardrails and Layer 2 structured decision schemas for group chat."""
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
import re
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from eureka.tasks.quoted_write import QUOTE_WRITE_ACTIONS
from eureka.tools.calendar_tools import ALLOWED_CALENDAR_PROPOSE_KEYS, CALENDAR_PROPOSE

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_SEARCH_KEYWORDS = 3
MAX_KEYWORD_CHARS = 64
MAX_SENDER_CHARS = 40
MAX_GROUP_SEARCH_DAYS = 30
MAX_GROUP_HISTORY_DAYS = 14

_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
HELP_CMD = re.compile(r"^(?:/help|帮助)$", re.I)
RESUME = re.compile(r"^(?:/continue|继续处理)(?:\s+([a-fA-F0-9-]{36}))?$")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)")
HARD_PII_RE = re.compile(
    rf"(?P<phone>{PHONE_RE.pattern})"
    r"|(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dXx])"
    r"|(?<!\d)(?P<card>[1-9](?:[ -]?\d){15,18})(?![ -]?\d)"
)

GroupEntityType = Literal["none", "email", "phone", "url", "code"]
GroupReplyReason = Literal["greeting", "unsupported", "ambiguous", "missing_quote"]
GroupHandoffReason = Literal["personal_data", "cross_group", "user_requested_dm", "quote_todo", "quote_meeting",
                             "group_todo"]
GROUP_ENTITY_TYPES = ("none", "email", "phone", "url", "code")
GROUP_REPLY_REASONS = ("greeting", "unsupported", "ambiguous", "missing_quote")
GROUP_HANDOFF_REASONS = ("personal_data", "cross_group", "user_requested_dm", "group_todo")


class GroupDateWindowError(ValueError):
    """The requested group search dates fall outside the allowed window."""

GroupIntent = Literal[
    "clarify",
    "quote",
    "history",
    "search",
    "group_detail",
    "group_meeting",
    "handoff_private",
    "reply_in_group",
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
    mention_me: bool = False
    entity_type: GroupEntityType = "none"


@dataclass(frozen=True)
class GroupRouteDecision:
    """Validated Layer 2 structured routing decision for a group @mention request."""
    intent: GroupIntent
    search_slots: GroupSearchSlots | None = None
    start_date: date | None = None
    end_date: date | None = None
    calendar_request: str | None = None
    handoff_scope: Literal["current_group", "personal"] = "personal"
    handoff_reason: GroupHandoffReason | None = None
    reply_reason: GroupReplyReason | None = None
    last_24_hours: bool = False
    clarification: dict | None = None


@dataclass(frozen=True)
class GroupToolAction:
    """Unified Agent Loop action wrapper for bound-current-group tool calls."""
    tool_id: str
    route: GroupRouteDecision


def _parse_optional_dates(arguments: dict) -> tuple[date | None, date | None]:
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
    return start_day, end_day


def parse_group_search_slots(
    arguments: object, *, now: datetime | None = None, validate_window: bool = True,
) -> GroupSearchSlots:
    """Validate LLM-produced GroupSearchSlots, deduplicating fallback and rejecting empty filters."""
    if not isinstance(arguments, dict):
        raise ValueError("group search slots must be an object")
    allowed = {"keywords", "fallback_keyword", "sender_name", "msg_type", "start_date", "end_date", "sort_by",
               "mention_me", "entity_type"}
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
            if (len(cleaned_sender) > MAX_SENDER_CHARS or not cleaned_sender.isprintable()
                    or cleaned_sender.startswith(("@", "＠"))):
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

    mention_me = arguments.get("mention_me", False)
    if type(mention_me) is not bool:
        raise ValueError("invalid mention_me")
    entity_type = arguments.get("entity_type", "none")
    if entity_type not in GROUP_ENTITY_TYPES:
        raise ValueError("invalid entity_type")
    start_day, end_day = _parse_optional_dates(arguments)
    if validate_window:
        resolve_date_window(start_day, end_day, max_days=MAX_GROUP_SEARCH_DAYS, now=now)

    if not keywords and not sender and msg_type == "all" and not mention_me and entity_type == "none":
        raise ValueError("at least one search filter is required")

    return GroupSearchSlots(
        keywords=tuple(keywords),
        fallback_keyword=fallback,
        sender_name=sender,
        msg_type=msg_type,
        start_date=start_day,
        end_date=end_day,
        sort_by=sort_by,
        mention_me=mention_me,
        entity_type=entity_type,
    )


def parse_group_route_decision(
    tool_name: str, arguments: object, *, has_quote: bool = False, now: datetime | None = None,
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
        if not set(arguments.keys()).issubset({"start_date", "end_date", "last_24_hours"}):
            raise ValueError("unexpected summarize_group_history arguments")
        start_day, end_day = _parse_optional_dates(arguments)
        last_24_hours = arguments.get("last_24_hours", False)
        if type(last_24_hours) is not bool or (last_24_hours and (start_day is not None or end_day is not None)):
            raise ValueError("use a calendar date range or a rolling 24-hour window")
        if last_24_hours:
            return GroupRouteDecision(intent="history", last_24_hours=True)
        resolve_date_window(start_day, end_day, max_days=MAX_GROUP_HISTORY_DAYS, now=now)
        return GroupRouteDecision(intent="history", start_date=start_day, end_date=end_day)

    if tool_name == "search_group_messages":
        slots = parse_group_search_slots(arguments, now=now)
        return GroupRouteDecision(intent="search", search_slots=slots)

    if tool_name == "read_group_detail":
        if arguments != {}:
            raise ValueError("unexpected read_group_detail arguments")
        return GroupRouteDecision(intent="group_detail")

    if tool_name == "schedule_whole_group_meeting":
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
        if set(arguments.keys()) != {"scope", "reason"}:
            raise ValueError("unexpected handoff_to_private arguments")
        scope = arguments.get("scope")
        reason = arguments["reason"]
        if reason in QUOTE_WRITE_ACTIONS:
            if not has_quote or scope != "current_group":
                raise ValueError("quoted writes require bound quote metadata")
            return GroupRouteDecision(intent="handoff_private", handoff_scope=scope, handoff_reason=reason)
        if scope not in ("personal", "current_group") or reason not in GROUP_HANDOFF_REASONS:
            raise ValueError("invalid handoff_to_private scope")
        if reason == "group_todo" and scope != "current_group":
            raise ValueError("group todo requires the bound source group")
        if scope == "current_group" and reason not in ("user_requested_dm", "group_todo"):
            raise ValueError("current-group handoff requires an explicit private reply request")
        return GroupRouteDecision(intent="handoff_private", handoff_scope=scope, handoff_reason=reason)

    if tool_name == "reply_in_group":
        if set(arguments.keys()) != {"reason"} or arguments["reason"] not in GROUP_REPLY_REASONS:
            raise ValueError("invalid reply_in_group reason")
        return GroupRouteDecision(intent="reply_in_group", reply_reason=arguments["reason"])

    raise ValueError(f"unknown group route tool: {tool_name}")


def this_week_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return Beijing Monday 00:00:00 of the current week through `now`."""
    current = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    monday = current.date() - timedelta(days=current.weekday())
    start = datetime.combine(monday, time.min, SHANGHAI)
    end = current if current > start else start + timedelta(seconds=1)
    return start, end


def resolve_date_window(
    start_date: date | None, end_date: date | None, *,
    max_days: int = MAX_GROUP_SEARCH_DAYS, now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Convert optional Beijing dates to a bounded [start, end] window (defaults to this week)."""
    current = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    if start_date is None and end_date is None:
        return this_week_window(current)
    start_day = start_date or end_date
    today = current.date()
    end_day = end_date or today
    if start_day > today or end_day > today or not 0 <= (end_day - start_day).days < max_days:
        raise GroupDateWindowError("date range out of bounds")
    start = datetime.combine(start_day, time.min, SHANGHAI)
    raw_end = datetime.combine(end_day + timedelta(days=1), time.min, SHANGHAI)
    end = min(raw_end, current)
    return start, max(end, start + timedelta(seconds=1))


def resolve_slot_window(slots: GroupSearchSlots, *, now: datetime | None = None) -> tuple[datetime, datetime]:
    """Convert optional slot dates to a bounded [start, end] Beijing window (defaults to this week)."""
    return resolve_date_window(slots.start_date, slots.end_date, now=now)


def contains_hard_pii(text: str) -> bool:
    for match in HARD_PII_RE.finditer(text):
        card = match["card"]
        if card is None:
            return True
        digits = [int(ch) for ch in card if ch.isdecimal()]
        prefix = sum(digit * weight for digit, weight in zip(digits, (1000, 100, 10, 1)))
        if digits[0] not in (3, 4, 5, 6, 9) and not 2221 <= prefix <= 2720:
            continue
        doubled = (digit * 2 for digit in digits[-2::-2])
        if (sum(digits[::-2]) + sum(value - 9 if value > 9 else value for value in doubled)) % 10 == 0:
            return True
    return False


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
    search_slots: GroupSearchSlots | None = None
    last_24_hours: bool = False
    requested_at: str = ""
    clarification: dict | None = None
    group_name: str = ""
    group_facts: dict | None = None

    def encode(self):
        return json.dumps(asdict(self), default=date.isoformat, ensure_ascii=False)

    @classmethod
    def decode(cls, data):
        raw = json.loads(data)
        if raw.get("search_slots") is not None:
            raw["search_slots"] = parse_group_search_slots(raw["search_slots"], validate_window=False)
        return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})


def _extract_trigger_id(data: object) -> str:
    if not isinstance(data, dict):
        return ""
    return _identifier(data.get("msgId"))


def parse_group_request(command, data, group):
    """Validate the group command envelope and extract quote metadata."""
    cleaned = command.strip()
    trigger_id = _extract_trigger_id(data)
    if not cleaned or HELP_CMD.fullmatch(cleaned):
        return GroupRequest("help", group, trigger_message_id=trigger_id)
    if len(cleaned.encode()) > 2048:
        return GroupRequest("oversize", group, trigger_message_id=trigger_id)

    quoted = _quoted_message(data)
    q_text, q_id, q_group = quoted if quoted is not None else ("", "", "")

    return GroupRequest(
        "route", group, question=cleaned,
        quote=q_text, message_id=q_id, quote_group=q_group,
        trigger_message_id=trigger_id,
        trigger_open_message_id=_identifier(data.get("openMessageId")) if isinstance(data, dict) else "",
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
    match = RESUME.fullmatch(command.strip())
    if match is None:
        return None
    try:
        return (UUID(match[1]) if match[1] else None,)
    except ValueError:
        return None
