"""Employee-scoped message history, keyword search and personal mentions over DWS MCP."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
from zoneinfo import ZoneInfo

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, SERVER_IM, SERVER_IM_MESSAGES,
)
from eureka.workplace.message_text import EUREKA_NAMES, mentions_eureka
from eureka.workplace.retrieval import Evidence, Page, SearchRequest, SearchScope

MCP_TOOL_LIST_MESSAGES = "list_conversation_message_v2"
MCP_TOOL_SEARCH_MESSAGES = "search_messages_by_keyword"
MCP_TOOL_SEARCH_MENTIONS = "search_at_me_message"
MCP_TOOL_UNREAD_CHATS = "unread_message_conversation_list"
MCP_TOOL_MGET_MESSAGES = "list_messages_by_ids"
MCP_TOOL_TOPIC_REPLIES = "list_topic_replies"
MESSAGE_PAGE_SIZE = 20
MESSAGE_PAGE_BUDGET = 3
THREAD_REPLIES_PAGE_BUDGET = 5
MAX_MGET_MESSAGE_IDS = 50
MAX_UNREAD_CHAT_COUNT = 50
MAX_MESSAGE_HISTORY_DAYS = 14
MAX_SEARCH_DAYS = 30
DEFAULT_SEARCH_DAYS = 14
DEFAULT_MENTION_DAYS = 7
MAX_SEARCH_KEYWORD = 64
MAX_SENDER_CHARS = 40
MAX_CONV_TITLE_CHARS = 60
MAX_SNIPPET_CHARS = 200
MAX_QUOTED_SNIPPET_CHARS = 120
MAX_DETAIL_CONTENT_CHARS = 2000
SHANGHAI = ZoneInfo("Asia/Shanghai")


_URL_RE = re.compile(r"https?://\S+", re.I)
_FILE_EXT_RE = re.compile(r"\.(?:pdf|docx?|xlsx?|pptx?|csv|zip|rar|7z|txt|md)\b", re.I)


def _detect_msg_types(row: dict, snippet: str) -> frozenset[str]:
    """Classify carrier types ('file', 'image', 'link') conservatively from DingTalk message payload."""
    kinds: set[str] = set()
    raw_type = str(row.get("msgType") or row.get("messageType") or row.get("contentType") or "").strip().lower()
    if raw_type in ("file", "spacefile", "dingtalkfile", "doc", "attachment"):
        kinds.add("file")
    elif raw_type in ("image", "photo", "picture", "pic"):
        kinds.add("image")
    elif raw_type in ("link", "oa", "actioncard", "interactivecard"):
        kinds.add("link")

    raw_content = row.get("content")
    parsed = None
    if isinstance(raw_content, dict):
        parsed = raw_content
    elif isinstance(raw_content, str):
        stripped = raw_content.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict):
                    parsed = obj
            except ValueError:
                parsed = None
    if isinstance(parsed, dict):
        lower_keys = {str(k).lower() for k in parsed.keys()}
        if lower_keys & {"filename", "filetype", "filesize", "spaceid", "fileid", "downloadcode"}:
            kinds.add("file")
        if lower_keys & {"picurl", "photocontent", "image", "imageurl", "mediaid"} and not (lower_keys & {"filename"}):
            kinds.add("image")
        if lower_keys & {"url", "messageurl", "pcmessageurl", "linkurl", "link"}:
            kinds.add("link")

    if _URL_RE.search(snippet):
        kinds.add("link")
    if _FILE_EXT_RE.search(snippet):
        kinds.add("file")
    if "[图片]" in snippet:
        kinds.add("image")
    return frozenset(kinds)


def _clean_text(value: str, *, max_len: int, focus_pattern: re.Pattern[str] | None = None) -> str:
    collapsed = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if len(collapsed) <= max_len:
        return collapsed
    if focus_pattern is not None:
        match = focus_pattern.search(collapsed)
        if match is not None and match.end() >= max_len:
            offset = max(0, match.start() - 24)
            collapsed = ("…" if offset else "") + collapsed[offset:]
            if len(collapsed) <= max_len:
                return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def _extract_snippet(
    raw_content: object, *, max_len: int = MAX_SNIPPET_CHARS, focus_pattern: re.Pattern[str] | None = None,
) -> str:
    if isinstance(raw_content, dict):
        for key in ("text", "content", "title", "summary"):
            val = raw_content.get(key)
            if isinstance(val, str) and val.strip():
                return _clean_text(val, max_len=max_len, focus_pattern=focus_pattern)
        return "[非文本消息]"
    if not isinstance(raw_content, str):
        return "[非文本消息]"
    stripped = raw_content.strip()
    if not stripped:
        return "[非文本消息]"
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return _extract_snippet(parsed, max_len=max_len, focus_pattern=focus_pattern)
    return _clean_text(stripped, max_len=max_len, focus_pattern=focus_pattern)


def _extract_quoted_prefix(row: dict, *, expected_conversation_id: str | None) -> str:
    """Attach same-conversation quoted reply context so summaries retain the topic being replied to."""
    quoted = row.get("quotedMessage")
    if not isinstance(quoted, dict):
        return ""
    quoted_cid = _extract_conversation_id(quoted)
    if expected_conversation_id and quoted_cid != expected_conversation_id:
        return ""
    quoted_text = _extract_snippet(quoted.get("content"), max_len=MAX_QUOTED_SNIPPET_CHARS)
    if not quoted_text or quoted_text == "[非文本消息]":
        return ""
    quoted_sender = _extract_sender(quoted)
    if quoted_sender and quoted_sender not in ("成员", "机器人"):
        return f"[回复 {quoted_sender}：{quoted_text}] "
    return f"[回复：{quoted_text}] "


def _extract_message_snippet(
    row: dict,
    *,
    expected_conversation_id: str | None,
    max_len: int = MAX_SNIPPET_CHARS,
    focus_pattern: re.Pattern[str] | None = None,
) -> str:
    body = _extract_snippet(row.get("content"), max_len=max_len, focus_pattern=focus_pattern)
    prefix = _extract_quoted_prefix(row, expected_conversation_id=expected_conversation_id)
    return f"{prefix}{body}" if prefix else body


def _valid_identifier(raw: object) -> str | None:
    if (not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 256
            or any(ch.isspace() or not ch.isprintable() for ch in raw.strip())):
        return None
    return raw.strip()


def _extract_message_id(row: dict) -> str | None:
    for key in ("openMessageId", "openMsgId", "messageId", "message_id", "msgId", "msg_id"):
        val = _valid_identifier(row.get(key))
        if val is not None:
            return val
    return None


def _extract_conversation_id(row: dict) -> str | None:
    for key in ("openConversationId", "openconversation_id", "conversationId", "conversation_id", "chatId", "chat_id", "cid", "openCid"):
        val = _valid_identifier(row.get(key))
        if val is not None:
            return val
    return None


def _extract_thread_id(row: dict) -> str:
    for key in ("openConvThreadId", "openConversationThreadId", "threadId", "thread_id", "topicId", "topic_id"):
        val = _valid_identifier(row.get(key))
        if val is not None:
            return val
    return ""


def _extract_sender(row: dict) -> str:
    raw_sender = row.get("sender")
    if isinstance(raw_sender, dict):
        raw_sender = raw_sender.get("name") or raw_sender.get("nick") or raw_sender.get("senderName")
    if isinstance(raw_sender, str) and raw_sender.strip() and raw_sender.strip().lower() != "null":
        return _clean_text(raw_sender, max_len=MAX_SENDER_CHARS)
    if row.get("sendType") == "robot":
        return "机器人"
    return "成员"


def _is_eureka_sender(row: dict, *, bot_user_ref: str | None, robot_code: str) -> bool:
    sender_id = _valid_identifier(row.get("senderId"))
    open_sender_id = _valid_identifier(row.get("senderOpenDingTalkId"))
    sender_robot_code = _valid_identifier(row.get("robotCode"))
    if bot_user_ref and bot_user_ref in (sender_id, open_sender_id):
        return True
    if robot_code and sender_robot_code == robot_code:
        return True

    # Some history responses carry only a robot's display name and send type.
    if (bot_user_ref and sender_id) or (robot_code and sender_robot_code):
        return False
    return row.get("sendType") == "robot" and _extract_sender(row).casefold() in EUREKA_NAMES


def _is_eureka_interaction(row: dict, *, bot_user_ref: str | None, robot_code: str) -> bool:
    if _is_eureka_sender(row, bot_user_ref=bot_user_ref, robot_code=robot_code):
        return True
    if bot_user_ref:
        mentions = row.get("atUsers")
        if isinstance(mentions, list) and any(
            isinstance(person, dict) and person.get("dingtalkId") == bot_user_ref for person in mentions
        ):
            return True
        at_open_ids = row.get("atOpenDingTalkIds")
        if isinstance(at_open_ids, list) and bot_user_ref in at_open_ids:
            return True

    content = row.get("content")
    if mentions_eureka(content):
        return True
    if isinstance(content, dict) and any(
        mentions_eureka(content.get(key)) for key in ("text", "content", "title", "summary")
    ):
        return True
    return False


def _parse_create_time_utc(raw_time: object) -> datetime | None:
    if isinstance(raw_time, (int, float)) and not isinstance(raw_time, bool) and raw_time > 0:
        seconds = raw_time / 1000.0 if raw_time > 10_000_000_000 else float(raw_time)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(raw_time, str) or not raw_time.strip():
        return None
    text = raw_time.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            local = datetime.strptime(text, fmt).replace(tzinfo=SHANGHAI)
            return local.astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        iso = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso)
        if dt.utcoffset() is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _parse_cursor_ms(cursor: str | None) -> int | None:
    if cursor is None:
        return None
    try:
        ms = int(cursor)
    except (TypeError, ValueError):
        return None
    return ms if ms > 0 else None


@dataclass
class DwsGroupMessagesMcpSource:
    """Read-only C07 RetrievalSource bound strictly to one verified principal and resolved group."""

    principal: Principal
    settings: DwsMcpSettings
    resolved_group_id: str
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    bot_user_ref: str | None = field(default=None, repr=False)
    deadline: float | None = field(default=None, repr=False)
    _verified: bool = field(default=False, init=False, repr=False)
    _seen_ids: set[str] = field(default_factory=set, init=False, repr=False)
    _request_seq: int = field(default=1, init=False, repr=False)

    def authorized(self, actor: Principal, scope: SearchScope) -> bool | None:
        if (actor != self.principal
                or not self.settings.allows_group_messages(actor)
                or scope.kind != "message"
                or (scope.tenant, scope.installation) != actor.scope[:2]
                or scope.container_ref != self.resolved_group_id
                or not self.grant_is_current()):
            return False
        if not self._verified:
            client = DwsMcpClient(self.settings, deadline=self.deadline)
            admission = client.check_cli_admission(self.access_token)
            if admission != "allowed":
                return False if admission == "denied" else None
            if not self.grant_is_current():
                return False
            identity = client.verify_self_identity(actor, self.access_token)
            if identity != "verified":
                return False if identity == "denied" else None
            self._verified = True
        return True if self.grant_is_current() else False

    def search(self, actor: Principal, request: SearchRequest, cursor: str | None) -> Page:
        if (actor != self.principal
                or not self.settings.allows_group_messages(actor)
                or request.scope.kind != "message"
                or request.scope.container_ref != self.resolved_group_id
                or request.dates is None
                or not self.grant_is_current()):
            return Page(status="denied")

        prev_ms = _parse_cursor_ms(cursor)
        if cursor is not None and prev_ms is None:
            return Page(status="unavailable")
        if prev_ms is not None:
            anchor_ms = prev_ms
            anchor_local = datetime.fromtimestamp(prev_ms / 1000.0, tz=SHANGHAI)
        else:
            anchor_ms = int(request.dates.end_utc.timestamp() * 1000)
            anchor_local = request.dates.end_utc.astimezone(SHANGHAI)

        self._request_seq += 1
        client = DwsMcpClient(self.settings, deadline=self.deadline)
        status, payloads = client.call_tool(
            SERVER_IM_MESSAGES,
            MCP_TOOL_LIST_MESSAGES,
            {
                "openconversation_id": request.scope.container_ref,
                "time": anchor_local.strftime("%Y-%m-%d %H:%M:%S"),
                "limit": MESSAGE_PAGE_SIZE,
                "forward": False,
                "mark_as_read": False,
            },
            self.access_token,
            request_id=self._request_seq,
        )
        if not self.grant_is_current():
            return Page(status="denied")
        if status != "ok":
            return Page(status="denied" if status == "denied" else "unavailable")

        page = _parse_message_page(
            request, payloads, anchor_ms=anchor_ms,
            bot_user_ref=self.bot_user_ref, robot_code=self.settings.binding.robot_code,
        )
        self._seen_ids.update(item.resource_ref for item in page.items)
        return page

    def visible(self, actor: Principal, item: Evidence) -> bool | None:
        return (
            actor == self.principal
            and item.scope.container_ref == self.resolved_group_id
            and item.resource_ref in self._seen_ids
            and self.grant_is_current()
        )


def _parse_message_page(
    request: SearchRequest, payloads, *, anchor_ms: int, bot_user_ref: str | None, robot_code: str,
) -> Page:
    pages = [part for part in (payloads or ()) if isinstance(part.get("messages"), list)]
    if len(pages) != 1:
        return Page(status="unavailable")
    page = pages[0]
    rows = page["messages"]
    if len(rows) > MESSAGE_PAGE_SIZE:
        return Page(status="unavailable")

    scope = request.scope
    start_utc = request.dates.start_utc
    start_ms = int(start_utc.timestamp() * 1000)
    items: list[Evidence] = []
    reached_range_start = False

    for row in rows:
        if not isinstance(row, dict):
            return Page(status="unavailable")
        msg_id = _extract_message_id(row)
        if msg_id is None:
            return Page(status="unavailable")
        row_cid = row.get("openConversationId")
        if isinstance(row_cid, str) and row_cid.strip() and row_cid != scope.container_ref:
            return Page(status="unavailable")
        occurred_at = _parse_create_time_utc(row.get("createTime"))
        if occurred_at is None:
            return Page(status="unavailable")
        if occurred_at < start_utc:
            reached_range_start = True
        if _is_eureka_interaction(row, bot_user_ref=bot_user_ref, robot_code=robot_code):
            continue

        raw_sender = row.get("sender")
        if isinstance(raw_sender, str) and raw_sender.strip():
            sender = _clean_text(raw_sender, max_len=MAX_SENDER_CHARS)
        elif row.get("sendType") == "robot":
            sender = "机器人"
        else:
            sender = "成员"

        snippet = _extract_message_snippet(row, expected_conversation_id=scope.container_ref)
        items.append(Evidence(
            scope=scope,
            resource_ref=msg_id,
            occurred_at=occurred_at,
            title=sender,
            snippet=snippet,
        ))

    has_more = page.get("hasMore")
    if has_more is False or reached_range_start:
        return Page(tuple(items), cursor=None, complete=True)
    if has_more is not True:
        # Missing or non-boolean hasMore cannot be treated as complete.
        return Page(tuple(items), cursor=None, complete=False)

    raw_next = page.get("nextCursor")
    if type(raw_next) is int and raw_next > 0:
        next_ms = raw_next
    elif isinstance(raw_next, str) and raw_next.isdigit() and int(raw_next) > 0:
        next_ms = int(raw_next)
    else:
        return Page(tuple(items), cursor=None, complete=False)

    if next_ms < start_ms:
        return Page(tuple(items), cursor=None, complete=True)
    if not rows or next_ms >= anchor_ms:
        # Stagnant cursor or empty page claiming hasMore=True -> stop honestly as partial.
        return Page(tuple(items), cursor=None, complete=False)
    return Page(tuple(items), cursor=str(next_ms), complete=False)


@dataclass(frozen=True)
class MessageSearchHit:
    open_message_id: str
    open_conversation_id: str
    conversation_title: str
    single_chat: bool
    occurred_at: datetime
    sender: str
    snippet: str
    thread_id: str = ""
    msg_types: frozenset[str] = field(default_factory=frozenset)
    eureka_interaction: bool = False


@dataclass(frozen=True)
class MessageSearchResult:
    status: str  # "ok", "no_match", "partial", "denied", "unavailable"
    hits: tuple[MessageSearchHit, ...] = ()
    conflicting_keys: tuple[tuple[str, str], ...] = field(default=(), repr=False)


def visible_message_hits(
    hits: Iterable[MessageSearchHit], *, bot_conversation_id: str | None,
) -> tuple[MessageSearchHit, ...]:
    """Exclude entire bot DMs across pages, but only individual interactions in groups."""
    rows = tuple(hits)
    excluded = {bot_conversation_id} if bot_conversation_id else set()
    for hit in rows:
        # Keyword search can return just the employee's question, without the bot's reply.
        if hit.single_chat and (hit.eureka_interaction or hit.conversation_title.strip().casefold() in EUREKA_NAMES):
            excluded.add(hit.open_conversation_id)
    return tuple(hit for hit in rows if hit.open_conversation_id not in excluded and not hit.eureka_interaction)


def _parse_message_search_page(
    payloads,
    *,
    resolved_group_id: str | None,
    start_utc: datetime,
    end_utc: datetime,
    bot_user_ref: str | None,
    robot_code: str,
    focus_pattern: re.Pattern[str] | None,
) -> tuple[str, list[MessageSearchHit], bool, str | None]:
    """Parse one conversation-grouped MCP page into validated hits and pagination state."""
    pages = [part for part in (payloads or ()) if isinstance(part.get("hasMore"), bool)]
    if not pages:
        return "unavailable", [], False, None
    page = pages[-1]
    raw_convs = page.get("conversationMessagesList")
    if raw_convs is None:
        raw_convs = []
    if not isinstance(raw_convs, list):
        return "unavailable", [], False, None

    hits: list[MessageSearchHit] = []
    for conv in raw_convs:
        if not isinstance(conv, dict):
            return "unavailable", [], False, None
        conv_cid = conv.get("openConversationId")
        if conv_cid is not None:
            if (not isinstance(conv_cid, str) or not conv_cid.strip() or len(conv_cid) > 256
                    or any(ch.isspace() or not ch.isprintable() for ch in conv_cid)):
                return "unavailable", [], False, None
            if resolved_group_id is not None and conv_cid != resolved_group_id:
                return "unavailable", [], False, None
        single_chat = conv.get("singleChat", False)
        if type(single_chat) is not bool or (resolved_group_id is not None and single_chat):
            return "unavailable", [], False, None
        # A mention in a colleague's DM does not identify them as the bot.
        is_interaction = _is_eureka_sender if single_chat else _is_eureka_interaction
        raw_title = conv.get("title")
        if isinstance(raw_title, str) and raw_title.strip():
            conv_title = _clean_text(raw_title, max_len=MAX_CONV_TITLE_CHARS)
        else:
            conv_title = "单聊" if single_chat else "群聊"

        rows = conv.get("messages")
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            return "unavailable", [], False, None
        for row in rows:
            if not isinstance(row, dict):
                return "unavailable", [], False, None
            msg_id = _extract_message_id(row)
            if msg_id is None:
                return "unavailable", [], False, None
            row_cid = row.get("openConversationId") or conv_cid
            if (not isinstance(row_cid, str) or not row_cid.strip() or len(row_cid) > 256
                    or any(ch.isspace() or not ch.isprintable() for ch in row_cid)):
                return "unavailable", [], False, None
            if ((conv_cid is not None and row_cid != conv_cid)
                    or (resolved_group_id is not None and row_cid != resolved_group_id)):
                return "unavailable", [], False, None
            occurred_at = _parse_create_time_utc(row.get("createTime"))
            if occurred_at is None:
                return "unavailable", [], False, None
            if occurred_at < start_utc or occurred_at >= end_utc:
                continue

            raw_sender = row.get("sender")
            if isinstance(raw_sender, str) and raw_sender.strip():
                sender = _clean_text(raw_sender, max_len=MAX_SENDER_CHARS)
            elif row.get("sendType") == "robot":
                sender = "机器人"
            else:
                sender = "成员"

            snippet = _extract_message_snippet(row, expected_conversation_id=row_cid, focus_pattern=focus_pattern)
            hits.append(MessageSearchHit(
                open_message_id=msg_id,
                open_conversation_id=row_cid,
                conversation_title=conv_title,
                single_chat=single_chat,
                occurred_at=occurred_at,
                sender=sender,
                snippet=snippet,
                thread_id=_extract_thread_id(row),
                msg_types=_detect_msg_types(row, snippet),
                eureka_interaction=is_interaction(
                    row, bot_user_ref=bot_user_ref, robot_code=robot_code,
                ),
            ))

    has_more = page["hasMore"]
    raw_next = page.get("nextCursor")
    if type(raw_next) is int and raw_next >= 0:
        raw_next = str(raw_next)
    next_cursor = raw_next.strip() if isinstance(raw_next, str) and raw_next.strip() else None
    return "ok", hits, has_more, next_cursor


def query_message_hits_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    keyword: str | None,
    start_utc: datetime,
    end_utc: datetime,
    grant_is_current: Callable[[], bool],
    resolved_group_id: str | None = None,
    sender_name: str | None = None,
    page_budget: int = MESSAGE_PAGE_BUDGET,
    bot_user_ref: str | None = None,
    bot_conversation_id: str | None = None,
    focus_pattern: re.Pattern[str] | None = None,
    deadline: float | None = None,
) -> MessageSearchResult:
    """Search by keyword, or query only the verified employee's mentions when keyword is None."""
    if (start_utc.utcoffset() is None or end_utc.utcoffset() is None
            or start_utc >= end_utc or page_budget < 1):
        return MessageSearchResult("unavailable")
    if keyword is not None:
        keyword = keyword.strip() if isinstance(keyword, str) else ""
        if not keyword or len(keyword) > MAX_SEARCH_KEYWORD or not keyword.isprintable():
            return MessageSearchResult("unavailable")
    if not settings.allows_group_messages(principal) or not isinstance(access_token, str) or not access_token.strip():
        return MessageSearchResult("denied")
    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    client = DwsMcpClient(settings, deadline=deadline)
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return MessageSearchResult("denied" if admission == "denied" else "unavailable")
    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    identity = client.verify_self_identity(principal, access_token)
    if identity != "verified":
        return MessageSearchResult("denied" if identity == "denied" else "unavailable")
    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    start_ms = int(start_utc.timestamp() * 1000)
    end_ms = int(end_utc.timestamp() * 1000)
    arguments: dict[str, object] = {
        "startTime": int(start_utc.timestamp() * 1000),
        "endTime": int(end_utc.timestamp() * 1000),
        "limit": MESSAGE_PAGE_SIZE,
    }
    if keyword is None:
        tool_name, cursor = MCP_TOOL_SEARCH_MENTIONS, "0"
    else:
        tool_name, cursor = MCP_TOOL_SEARCH_MESSAGES, ""
        arguments["keyword"] = keyword
    if resolved_group_id is not None:
        arguments["openConversationId"] = resolved_group_id
    seen_cursors = {cursor}
    seen_hits: dict[tuple[str, str], MessageSearchHit | None] = {}
    complete = False

    for page_num in range(page_budget):
        if grant_is_current() is not True:
            return MessageSearchResult("denied")
        call_status, payloads = client.call_tool(
            SERVER_IM_MESSAGES,
            tool_name,
            {**arguments, "cursor": cursor},
            access_token,
            request_id=2 + page_num,
        )
        if grant_is_current() is not True:
            return MessageSearchResult("denied")
        if call_status != "ok":
            if call_status == "denied":
                return MessageSearchResult("denied")
            if seen_hits:
                complete = False
                break
            return MessageSearchResult("unavailable")

        parse_status, page_hits, has_more, next_cursor = _parse_message_search_page(
            payloads,
            resolved_group_id=resolved_group_id,
            start_utc=start_utc,
            end_utc=end_utc,
            bot_user_ref=bot_user_ref,
            robot_code=settings.binding.robot_code,
            focus_pattern=focus_pattern,
        )
        if parse_status != "ok":
            # Cross-conversation leak or malformed payload fails closed and drops partial hits.
            return MessageSearchResult("unavailable")

        added = 0
        for hit in page_hits:
            key = (hit.open_conversation_id, hit.open_message_id)
            if key not in seen_hits:
                seen_hits[key] = hit
                added += 1
            elif seen_hits[key] != hit:
                seen_hits[key] = None

        if not has_more:
            complete = True
            break
        if not next_cursor or next_cursor in seen_cursors or added == 0:
            complete = False
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    collected = visible_message_hits(
        (hit for hit in seen_hits.values() if hit is not None), bot_conversation_id=bot_conversation_id,
    )
    conflicts = tuple(key for key, hit in seen_hits.items() if hit is None)
    complete = complete and not conflicts
    if isinstance(sender_name, str) and sender_name.strip():
        sender_cf = sender_name.strip().casefold()
        collected = tuple(hit for hit in collected if sender_cf in hit.sender.casefold())

    ordered = sorted(collected, key=lambda hit: hit.occurred_at, reverse=True)
    status = "partial" if not complete else "ok" if ordered else "no_match"
    return MessageSearchResult(status, tuple(ordered), conflicts)


def list_group_history_hits_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    resolved_group_id: str,
    start_utc: datetime,
    end_utc: datetime,
    grant_is_current: Callable[[], bool],
    sender_name: str | None = None,
    msg_type: str = "all",
    page_budget: int = MESSAGE_PAGE_BUDGET,
    bot_user_ref: str | None = None,
    message_budget: int | None = None,
    focus_pattern: re.Pattern[str] | None = None,
) -> MessageSearchResult:
    """Scan bounded group history (mark_as_read=false) for sender/msg_type queries without keywords."""
    cid = _valid_identifier(resolved_group_id)
    if (cid is None or start_utc.utcoffset() is None or end_utc.utcoffset() is None
            or start_utc >= end_utc or page_budget < 1):
        return MessageSearchResult("unavailable")
    if msg_type not in ("all", "file", "image", "link"):
        return MessageSearchResult("unavailable")
    if message_budget is not None and (type(message_budget) is not int or message_budget < 1):
        return MessageSearchResult("unavailable")
    if not settings.allows_group_messages(principal) or not isinstance(access_token, str) or not access_token.strip():
        return MessageSearchResult("denied")
    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    client = DwsMcpClient(settings)
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return MessageSearchResult("denied" if admission == "denied" else "unavailable")
    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    identity = client.verify_self_identity(principal, access_token)
    if identity != "verified":
        return MessageSearchResult("denied" if identity == "denied" else "unavailable")
    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    start_ms = int(start_utc.timestamp() * 1000)
    anchor_ms = int(end_utc.timestamp() * 1000)
    seen_ids: set[str] = set()
    collected: list[MessageSearchHit] = []
    complete = False
    remaining = message_budget

    for page_num in range(page_budget):
        if grant_is_current() is not True:
            return MessageSearchResult("denied")
        anchor_local = datetime.fromtimestamp(anchor_ms / 1000.0, tz=SHANGHAI)
        limit = MESSAGE_PAGE_SIZE if remaining is None else min(MESSAGE_PAGE_SIZE, remaining)
        call_status, payloads = client.call_tool(
            SERVER_IM_MESSAGES,
            MCP_TOOL_LIST_MESSAGES,
            {
                "openconversation_id": cid,
                "time": anchor_local.strftime("%Y-%m-%d %H:%M:%S"),
                "limit": limit,
                "forward": False,
                "mark_as_read": False,
            },
            access_token,
            request_id=2 + page_num,
        )
        if grant_is_current() is not True:
            return MessageSearchResult("denied")
        if call_status != "ok":
            if call_status == "denied":
                return MessageSearchResult("denied")
            if collected:
                complete = False
                break
            return MessageSearchResult("unavailable")

        pages = [part for part in (payloads or ()) if isinstance(part.get("messages"), list)]
        if len(pages) != 1:
            return MessageSearchResult("unavailable")
        page = pages[0]
        rows = page["messages"]
        if len(rows) > limit:
            return MessageSearchResult("unavailable")
        if remaining is not None:
            remaining -= len(rows)

        reached_start = False
        for row in rows:
            if not isinstance(row, dict):
                return MessageSearchResult("unavailable")
            msg_id = _extract_message_id(row)
            if msg_id is None:
                return MessageSearchResult("unavailable")
            row_cid = row.get("openConversationId")
            if isinstance(row_cid, str) and row_cid.strip() and row_cid != cid:
                return MessageSearchResult("unavailable")
            occurred_at = _parse_create_time_utc(row.get("createTime"))
            if occurred_at is None:
                return MessageSearchResult("unavailable")
            if occurred_at < start_utc:
                reached_start = True
                continue
            if occurred_at > end_utc:
                continue
            if msg_id in seen_ids:
                continue
            seen_ids.add(msg_id)
            if _is_eureka_interaction(row, bot_user_ref=bot_user_ref, robot_code=settings.binding.robot_code):
                continue
            snippet = _extract_message_snippet(row, expected_conversation_id=cid, focus_pattern=focus_pattern)
            collected.append(MessageSearchHit(
                open_message_id=msg_id,
                open_conversation_id=cid,
                conversation_title="本群",
                single_chat=False,
                occurred_at=occurred_at,
                sender=_extract_sender(row),
                snippet=snippet,
                thread_id=_extract_thread_id(row),
                msg_types=_detect_msg_types(row, snippet),
            ))

        has_more = page.get("hasMore")
        if has_more is False or reached_start:
            complete = True
            break
        if has_more is not True or remaining == 0:
            complete = False
            break
        raw_next = page.get("nextCursor")
        if type(raw_next) is int and raw_next > 0:
            next_ms = raw_next
        elif isinstance(raw_next, str) and raw_next.isdigit() and int(raw_next) > 0:
            next_ms = int(raw_next)
        else:
            complete = False
            break
        if next_ms < start_ms:
            complete = True
            break
        if not rows or next_ms >= anchor_ms:
            complete = False
            break
        anchor_ms = next_ms

    if grant_is_current() is not True:
        return MessageSearchResult("denied")

    if isinstance(sender_name, str) and sender_name.strip():
        sender_cf = sender_name.strip().casefold()
        collected = [hit for hit in collected if sender_cf in hit.sender.casefold()]
    if msg_type != "all":
        collected = [hit for hit in collected if msg_type in hit.msg_types]

    collected.sort(key=lambda hit: hit.occurred_at, reverse=True)
    if not collected:
        return MessageSearchResult("no_match" if complete else "partial")
    return MessageSearchResult("ok" if complete else "partial", tuple(collected))


@dataclass(frozen=True)
class UnreadConversation:
    open_conversation_id: str
    title: str
    single_chat: bool = False
    unread_count: int | None = None
    muted: bool = False
    last_message_at: datetime | None = None


@dataclass(frozen=True)
class UnreadChatsResult:
    status: str  # "ok", "no_match", "denied", "unavailable"
    conversations: tuple[UnreadConversation, ...] = ()


def _valid_conversation_id(raw: object) -> str | None:
    if (not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 256
            or any(ch.isspace() or not ch.isprintable() for ch in raw.strip())):
        return None
    return raw.strip()


def _extract_unread_count(row: dict) -> int | None:
    # Only surface an explicit unread message count when the upstream provides one.
    # DingTalk's unreadPoint is a red-dot indicator (0/1), not a reliable per-chat count.
    for key in ("unreadCount", "unread", "unReadCount", "unreadNum"):
        val = row.get(key)
        if type(val) is int and val > 0:
            return val
    return None


def _parse_unread_chats(payloads) -> tuple[str, list[UnreadConversation]]:
    raw_rows = None
    saw_empty_success = False
    for part in (payloads or ()):
        if not isinstance(part, dict):
            continue
        for key in ("conversations", "list", "conversationList", "unreadConversations"):
            if key in part:
                if isinstance(part[key], list):
                    raw_rows = part[key]
                    break
                if part[key] is None:
                    saw_empty_success = True
        if raw_rows is not None:
            break
        inner = part.get("result")
        if isinstance(inner, dict):
            for key in ("conversations", "list", "conversationList", "unreadConversations"):
                if key in inner:
                    if isinstance(inner[key], list):
                        raw_rows = inner[key]
                        break
                    if inner[key] is None:
                        saw_empty_success = True
            if raw_rows is not None:
                break
            if part.get("success") is True and not inner:
                saw_empty_success = True
        elif part.get("success") is True and inner is None:
            saw_empty_success = True

    if raw_rows is None:
        return ("ok", []) if saw_empty_success else ("unavailable", [])

    items: list[UnreadConversation] = []
    seen_ids: set[str] = set()
    for row in raw_rows:
        if not isinstance(row, dict):
            return "unavailable", []
        cid = None
        for key in ("openConversationId", "conversationId", "conversation_id", "cid", "openCid"):
            cid = _valid_conversation_id(row.get(key))
            if cid is not None:
                break
        if cid is None:
            return "unavailable", []
        if cid in seen_ids:
            continue
        seen_ids.add(cid)

        single_chat = bool(row.get("singleChat", False))
        title = ""
        for key in ("title", "conversationTitle", "conversationName", "groupName", "chatTitle", "name", "showName"):
            raw_t = row.get(key)
            if isinstance(raw_t, str) and raw_t.strip():
                title = _clean_text(raw_t, max_len=MAX_CONV_TITLE_CHARS)
                break
        if not title:
            title = "单聊" if single_chat else "群聊"

        muted = bool(row.get("notificationOff"))
        last_at = _parse_create_time_utc(row.get("lastMsgCreateAt"))
        items.append(UnreadConversation(
            open_conversation_id=cid,
            title=title,
            single_chat=single_chat,
            unread_count=_extract_unread_count(row),
            muted=muted,
            last_message_at=last_at,
        ))
    return "ok", items


def list_unread_chats_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    grant_is_current: Callable[[], bool],
    count: int | None = None,
    exclude_muted: bool = False,
) -> UnreadChatsResult:
    """List the verified employee's conversations that currently have unread messages (read-only)."""
    if count is not None and (type(count) is not int or not 1 <= count <= MAX_UNREAD_CHAT_COUNT):
        return UnreadChatsResult("unavailable")
    if type(exclude_muted) is not bool:
        return UnreadChatsResult("unavailable")
    if not settings.allows_group_messages(principal) or not isinstance(access_token, str) or not access_token.strip():
        return UnreadChatsResult("denied")
    if grant_is_current() is not True:
        return UnreadChatsResult("denied")

    client = DwsMcpClient(settings)
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return UnreadChatsResult("denied" if admission == "denied" else "unavailable")
    if grant_is_current() is not True:
        return UnreadChatsResult("denied")

    identity = client.verify_self_identity(principal, access_token)
    if identity != "verified":
        return UnreadChatsResult("denied" if identity == "denied" else "unavailable")
    if grant_is_current() is not True:
        return UnreadChatsResult("denied")

    arguments: dict[str, object] = {}
    if count is not None:
        arguments["count"] = count
    if exclude_muted:
        arguments["excludeMuted"] = True

    call_status, payloads = client.call_tool(
        SERVER_IM_MESSAGES,
        MCP_TOOL_UNREAD_CHATS,
        arguments,
        access_token,
        request_id=2,
    )
    if grant_is_current() is not True:
        return UnreadChatsResult("denied")
    if call_status != "ok":
        return UnreadChatsResult("denied" if call_status == "denied" else "unavailable")

    parse_status, conversations = _parse_unread_chats(payloads)
    if parse_status != "ok":
        return UnreadChatsResult("unavailable")

    if exclude_muted:
        conversations = [conv for conv in conversations if not conv.muted]
    cap = count if count is not None else MAX_UNREAD_CHAT_COUNT
    conversations = conversations[:cap]
    if grant_is_current() is not True:
        return UnreadChatsResult("denied")
    if not conversations:
        return UnreadChatsResult("no_match")
    return UnreadChatsResult("ok", tuple(conversations))


def _verify_messages_principal(
    settings: DwsMcpSettings,
    principal: Principal,
    access_token: str,
    grant_is_current: Callable[[], bool],
) -> tuple[str, DwsMcpClient | None]:
    if not settings.allows_group_messages(principal) or not isinstance(access_token, str) or not access_token.strip():
        return "denied", None
    if grant_is_current() is not True:
        return "denied", None
    client = DwsMcpClient(settings)
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return ("denied" if admission == "denied" else "unavailable"), None
    if grant_is_current() is not True:
        return "denied", None
    identity = client.verify_self_identity(principal, access_token)
    if identity != "verified":
        return ("denied" if identity == "denied" else "unavailable"), None
    if grant_is_current() is not True:
        return "denied", None
    return "ok", client


@dataclass(frozen=True)
class MessageDetail:
    open_message_id: str
    open_conversation_id: str
    occurred_at: datetime
    sender: str
    content: str = field(repr=False)
    thread_id: str = ""
    quoted_message_id: str = ""
    quoted_sender: str = ""
    quoted_content: str = field(default="", repr=False)


@dataclass(frozen=True)
class MessageMgetResult:
    status: str  # "ok", "no_match", "denied", "unavailable"
    messages: tuple[MessageDetail, ...] = field(default=(), repr=False)
    missing_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ThreadReply:
    open_message_id: str
    open_conversation_id: str
    thread_id: str
    occurred_at: datetime
    sender: str
    content: str = field(repr=False)
    eureka_interaction: bool = False


@dataclass(frozen=True)
class ThreadRepliesResult:
    status: str  # "ok", "no_match", "partial", "not_thread", "denied", "unavailable"
    open_conversation_id: str = ""
    thread_id: str = ""
    replies: tuple[ThreadReply, ...] = field(default=(), repr=False)
    resolved_from_message_id: str = ""


def _locate_list_container(payloads, keys: tuple[str, ...]) -> tuple[list | None, dict | None, bool]:
    """Find a list container in MCP payloads along with its enclosing page dict."""
    saw_empty_success = False
    for part in (payloads or ()):
        if not isinstance(part, dict):
            continue
        for key in keys:
            if key in part:
                if isinstance(part[key], list):
                    return part[key], part, False
                if part[key] is None:
                    saw_empty_success = True
        inner = part.get("result")
        if isinstance(inner, dict):
            for key in keys:
                if key in inner:
                    if isinstance(inner[key], list):
                        return inner[key], inner, False
                    if inner[key] is None:
                        saw_empty_success = True
            if part.get("success") is True and not inner:
                saw_empty_success = True
        elif part.get("success") is True and inner is None:
            saw_empty_success = True
    return None, None, saw_empty_success


def _extract_quoted_fields(row: dict) -> tuple[str, str, str]:
    quoted = None
    for key in ("quotedMessage", "quoteMessage", "replyMessage", "repliedMessage"):
        val = row.get(key)
        if isinstance(val, dict):
            quoted = val
            break
    if quoted is None:
        return "", "", ""
    q_id = _extract_message_id(quoted) or ""
    q_sender = _extract_sender(quoted) if (quoted.get("sender") or quoted.get("sendType")) else ""
    q_content = _extract_snippet(quoted.get("content") or quoted.get("text"), max_len=MAX_SNIPPET_CHARS)
    return q_id, q_sender, q_content


def _parse_mget_messages(
    payloads,
    *,
    requested_ids: list[str],
    expected_conversation_id: str | None = None,
) -> tuple[str, list[MessageDetail], list[str]]:
    raw_rows, _, saw_empty = _locate_list_container(payloads, ("messages", "list", "items", "records"))
    if raw_rows is None:
        if saw_empty:
            return "ok", [], list(requested_ids)
        return "unavailable", [], []

    allowed = set(requested_ids)
    by_id: dict[str, MessageDetail] = {}
    for row in raw_rows:
        if not isinstance(row, dict):
            return "unavailable", [], []
        msg_id = _extract_message_id(row)
        if msg_id is None:
            return "unavailable", [], []
        if msg_id not in allowed or msg_id in by_id:
            continue
        cid = _extract_conversation_id(row)
        if cid is None:
            return "unavailable", [], []
        if expected_conversation_id is not None and cid != expected_conversation_id:
            return "unavailable", [], []
        occurred_at = _parse_create_time_utc(row.get("createTime"))
        if occurred_at is None:
            return "unavailable", [], []
        q_id, q_sender, q_content = _extract_quoted_fields(row)
        by_id[msg_id] = MessageDetail(
            open_message_id=msg_id,
            open_conversation_id=cid,
            occurred_at=occurred_at,
            sender=_extract_sender(row),
            content=_extract_snippet(row.get("content"), max_len=MAX_DETAIL_CONTENT_CHARS),
            thread_id=_extract_thread_id(row),
            quoted_message_id=q_id,
            quoted_sender=q_sender,
            quoted_content=q_content,
        )

    ordered = [by_id[mid] for mid in requested_ids if mid in by_id]
    missing = [mid for mid in requested_ids if mid not in by_id]
    return "ok", ordered, missing


def fetch_messages_by_ids_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    message_ids: list[str] | tuple[str, ...],
    grant_is_current: Callable[[], bool],
    expected_conversation_id: str | None = None,
) -> MessageMgetResult:
    """Internal channel (+messages-mget): batch fetch full details for 1-50 verified openMessageIds."""
    if not isinstance(message_ids, (list, tuple)) or not message_ids:
        return MessageMgetResult("unavailable")
    deduped: list[str] = []
    seen: set[str] = set()
    for raw_id in message_ids:
        clean = _valid_identifier(raw_id)
        if clean is None:
            return MessageMgetResult("unavailable")
        if clean not in seen:
            seen.add(clean)
            deduped.append(clean)
    if not 1 <= len(deduped) <= MAX_MGET_MESSAGE_IDS:
        return MessageMgetResult("unavailable")
    clean_expected_cid: str | None = None
    if expected_conversation_id is not None:
        clean_expected_cid = _valid_identifier(expected_conversation_id)
        if clean_expected_cid is None:
            return MessageMgetResult("unavailable")

    verify_status, client = _verify_messages_principal(settings, principal, access_token, grant_is_current)
    if verify_status != "ok" or client is None:
        return MessageMgetResult(verify_status)

    call_status, payloads = client.call_tool(
        SERVER_IM,
        MCP_TOOL_MGET_MESSAGES,
        {"openMsgIds": deduped},
        access_token,
        request_id=2,
    )
    if grant_is_current() is not True:
        return MessageMgetResult("denied")
    if call_status != "ok":
        return MessageMgetResult("denied" if call_status == "denied" else "unavailable")

    parse_status, ordered, missing = _parse_mget_messages(
        payloads, requested_ids=deduped, expected_conversation_id=clean_expected_cid,
    )
    if parse_status != "ok":
        return MessageMgetResult("unavailable")
    if grant_is_current() is not True:
        return MessageMgetResult("denied")
    if not ordered:
        return MessageMgetResult("no_match", missing_ids=tuple(missing))
    return MessageMgetResult("ok", messages=tuple(ordered), missing_ids=tuple(missing))


def _parse_topic_replies_page(
    payloads,
    *,
    target_conversation_id: str,
    target_thread_id: str,
    bot_user_ref: str | None,
    robot_code: str,
) -> tuple[str, list[ThreadReply], bool | None, int | None]:
    raw_rows, page, saw_empty = _locate_list_container(
        payloads, ("replies", "messages", "list", "items", "records"),
    )
    if raw_rows is None:
        if saw_empty:
            return "ok", [], False, None
        return "unavailable", [], None, None
    if len(raw_rows) > MESSAGE_PAGE_SIZE * 2:
        return "unavailable", [], None, None

    replies: list[ThreadReply] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            return "unavailable", [], None, None
        msg_id = _extract_message_id(row)
        if msg_id is None:
            return "unavailable", [], None, None
        row_cid = _extract_conversation_id(row)
        if row_cid is not None and row_cid != target_conversation_id:
            return "unavailable", [], None, None
        occurred_at = _parse_create_time_utc(row.get("createTime"))
        if occurred_at is None:
            return "unavailable", [], None, None
        replies.append(ThreadReply(
            open_message_id=msg_id,
            open_conversation_id=target_conversation_id,
            thread_id=_extract_thread_id(row) or target_thread_id,
            occurred_at=occurred_at,
            sender=_extract_sender(row),
            content=_extract_snippet(row.get("content"), max_len=MAX_DETAIL_CONTENT_CHARS),
            eureka_interaction=_is_eureka_interaction(row, bot_user_ref=bot_user_ref, robot_code=robot_code),
        ))

    has_more = page.get("hasMore") if isinstance(page, dict) else None
    if not isinstance(has_more, bool):
        return "ok", replies, None, None

    next_ms: int | None = None
    if has_more and isinstance(page, dict):
        raw_next = page.get("nextCursor")
        if type(raw_next) is int and raw_next > 0:
            next_ms = raw_next
        elif isinstance(raw_next, str) and raw_next.strip().isdigit() and int(raw_next.strip()) > 0:
            next_ms = int(raw_next.strip())
    return "ok", replies, has_more, next_ms


def list_thread_replies_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    grant_is_current: Callable[[], bool],
    conversation_id: str | None = None,
    thread_id: str | None = None,
    root_message_id: str | None = None,
    page_budget: int = THREAD_REPLIES_PAGE_BUDGET,
    bot_user_ref: str | None = None,
) -> ThreadRepliesResult:
    """Internal channel (+thread-replies): paginate topic replies by (conversation_id, thread_id) or root_message_id."""
    if type(page_budget) is not int or not 1 <= page_budget <= 20:
        return ThreadRepliesResult("unavailable")
    clean_cid = _valid_identifier(conversation_id) if conversation_id is not None else None
    clean_tid = _valid_identifier(thread_id) if thread_id is not None else None
    clean_root = _valid_identifier(root_message_id) if root_message_id is not None else None
    if conversation_id is not None and clean_cid is None:
        return ThreadRepliesResult("unavailable")
    if thread_id is not None and clean_tid is None:
        return ThreadRepliesResult("unavailable")
    if root_message_id is not None and clean_root is None:
        return ThreadRepliesResult("unavailable")

    if clean_root is not None:
        if clean_tid is not None:
            return ThreadRepliesResult("unavailable")
    elif clean_cid is None or clean_tid is None:
        return ThreadRepliesResult("unavailable")

    verify_status, client = _verify_messages_principal(settings, principal, access_token, grant_is_current)
    if verify_status != "ok" or client is None:
        return ThreadRepliesResult(verify_status)

    req_seq = 2
    target_cid = clean_cid or ""
    target_tid = clean_tid or ""
    resolved_from = ""

    if clean_root is not None:
        resolved_from = clean_root
        mget_status, mget_payloads = client.call_tool(
            SERVER_IM,
            MCP_TOOL_MGET_MESSAGES,
            {"openMsgIds": [clean_root]},
            access_token,
            request_id=req_seq,
        )
        req_seq += 1
        if grant_is_current() is not True:
            return ThreadRepliesResult("denied")
        if mget_status != "ok":
            return ThreadRepliesResult("denied" if mget_status == "denied" else "unavailable", resolved_from_message_id=resolved_from)
        parse_st, found, _ = _parse_mget_messages(mget_payloads, requested_ids=[clean_root])
        if parse_st != "ok":
            return ThreadRepliesResult("unavailable", resolved_from_message_id=resolved_from)
        if not found or not found[0].thread_id:
            return ThreadRepliesResult("not_thread", resolved_from_message_id=resolved_from)
        root_msg = found[0]
        if clean_cid is not None and root_msg.open_conversation_id != clean_cid:
            return ThreadRepliesResult("denied", resolved_from_message_id=resolved_from)
        target_cid = root_msg.open_conversation_id
        target_tid = root_msg.thread_id

    seen_ids: set[str] = set()
    seen_cursors: set[int] = set()
    collected: list[ThreadReply] = []
    start_time_str: str | None = None
    complete = False

    for _ in range(page_budget):
        if grant_is_current() is not True:
            return ThreadRepliesResult("denied")
        args: dict[str, object] = {
            "openconversationId": target_cid,
            "topicId": target_tid,
            "pageSize": MESSAGE_PAGE_SIZE,
            "forward": False,
        }
        if start_time_str is not None:
            args["startTime"] = start_time_str
        call_status, payloads = client.call_tool(
            SERVER_IM_MESSAGES,
            MCP_TOOL_TOPIC_REPLIES,
            args,
            access_token,
            request_id=req_seq,
        )
        req_seq += 1
        if grant_is_current() is not True:
            return ThreadRepliesResult("denied")
        if call_status != "ok":
            if call_status == "denied":
                return ThreadRepliesResult("denied")
            if collected:
                complete = False
                break
            return ThreadRepliesResult(
                "unavailable",
                open_conversation_id=target_cid,
                thread_id=target_tid,
                resolved_from_message_id=resolved_from,
            )

        parse_st, page_replies, has_more, next_ms = _parse_topic_replies_page(
            payloads, target_conversation_id=target_cid, target_thread_id=target_tid,
            bot_user_ref=bot_user_ref, robot_code=settings.binding.robot_code,
        )
        if parse_st != "ok":
            return ThreadRepliesResult(
                "unavailable",
                open_conversation_id=target_cid,
                thread_id=target_tid,
                resolved_from_message_id=resolved_from,
            )

        added = 0
        for rep in page_replies:
            if rep.open_message_id not in seen_ids:
                seen_ids.add(rep.open_message_id)
                added += 1
                if not rep.eureka_interaction:
                    collected.append(rep)

        if has_more is False:
            complete = True
            break
        if has_more is not True or next_ms is None or next_ms in seen_cursors or added == 0:
            complete = False
            break
        seen_cursors.add(next_ms)
        start_time_str = datetime.fromtimestamp(next_ms / 1000.0, tz=SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")

    if grant_is_current() is not True:
        return ThreadRepliesResult("denied")

    collected.sort(key=lambda rep: (rep.occurred_at, rep.open_message_id))
    if not collected:
        return ThreadRepliesResult(
            "no_match" if complete else "partial",
            open_conversation_id=target_cid,
            thread_id=target_tid,
            resolved_from_message_id=resolved_from,
        )
    return ThreadRepliesResult(
        "ok" if complete else "partial",
        open_conversation_id=target_cid,
        thread_id=target_tid,
        replies=tuple(collected),
        resolved_from_message_id=resolved_from,
    )
