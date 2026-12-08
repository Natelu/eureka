"""Employee-scoped message history, keyword search and personal mentions over DWS MCP."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from zoneinfo import ZoneInfo

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, SERVER_IM_MESSAGES,
)
from eureka.workplace.retrieval import Evidence, Page, SearchRequest, SearchScope

MCP_TOOL_LIST_MESSAGES = "list_conversation_message_v2"
MCP_TOOL_SEARCH_MESSAGES = "search_messages_by_keyword"
MCP_TOOL_SEARCH_MENTIONS = "search_at_me_message"
MCP_TOOL_UNREAD_CHATS = "unread_message_conversation_list"
MESSAGE_PAGE_SIZE = 20
MESSAGE_PAGE_BUDGET = 3
MAX_UNREAD_CHAT_COUNT = 50
MAX_MESSAGE_HISTORY_DAYS = 14
MAX_SEARCH_DAYS = 30
DEFAULT_SEARCH_DAYS = 14
DEFAULT_MENTION_DAYS = 7
MAX_SEARCH_KEYWORD = 64
MAX_SENDER_CHARS = 40
MAX_CONV_TITLE_CHARS = 60
MAX_SNIPPET_CHARS = 200
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _clean_text(value: str, *, max_len: int) -> str:
    collapsed = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def _extract_snippet(raw_content: object) -> str:
    if isinstance(raw_content, dict):
        for key in ("text", "content", "title", "summary"):
            val = raw_content.get(key)
            if isinstance(val, str) and val.strip():
                return _clean_text(val, max_len=MAX_SNIPPET_CHARS)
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
            return _extract_snippet(parsed)
    return _clean_text(stripped, max_len=MAX_SNIPPET_CHARS)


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
            client = DwsMcpClient(self.settings)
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
        client = DwsMcpClient(self.settings)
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

        page = _parse_message_page(request, payloads, anchor_ms=anchor_ms)
        self._seen_ids.update(item.resource_ref for item in page.items)
        return page

    def visible(self, actor: Principal, item: Evidence) -> bool | None:
        return (
            actor == self.principal
            and item.scope.container_ref == self.resolved_group_id
            and item.resource_ref in self._seen_ids
            and self.grant_is_current()
        )


def _parse_message_page(request: SearchRequest, payloads, *, anchor_ms: int) -> Page:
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
        msg_id = row.get("openMessageId") or row.get("messageId")
        if (not isinstance(msg_id, str) or not msg_id.strip() or len(msg_id) > 256
                or any(ch.isspace() or not ch.isprintable() for ch in msg_id)):
            return Page(status="unavailable")
        row_cid = row.get("openConversationId")
        if isinstance(row_cid, str) and row_cid.strip() and row_cid != scope.container_ref:
            return Page(status="unavailable")
        occurred_at = _parse_create_time_utc(row.get("createTime"))
        if occurred_at is None:
            return Page(status="unavailable")
        if occurred_at < start_utc:
            reached_range_start = True

        raw_sender = row.get("sender")
        if isinstance(raw_sender, str) and raw_sender.strip():
            sender = _clean_text(raw_sender, max_len=MAX_SENDER_CHARS)
        elif row.get("sendType") == "robot":
            sender = "机器人"
        else:
            sender = "成员"

        snippet = _extract_snippet(row.get("content"))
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


@dataclass(frozen=True)
class MessageSearchResult:
    status: str  # "ok", "no_match", "partial", "denied", "unavailable"
    hits: tuple[MessageSearchHit, ...] = ()


def _parse_message_search_page(
    payloads,
    *,
    resolved_group_id: str | None,
    start_utc: datetime,
    end_utc: datetime,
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
        single_chat = bool(conv.get("singleChat", False))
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
            msg_id = row.get("openMessageId") or row.get("messageId")
            if (not isinstance(msg_id, str) or not msg_id.strip() or len(msg_id) > 256
                    or any(ch.isspace() or not ch.isprintable() for ch in msg_id)):
                return "unavailable", [], False, None
            row_cid = row.get("openConversationId") or conv_cid
            if (not isinstance(row_cid, str) or not row_cid.strip() or len(row_cid) > 256
                    or any(ch.isspace() or not ch.isprintable() for ch in row_cid)):
                return "unavailable", [], False, None
            if conv_cid is not None and row_cid != conv_cid:
                return "unavailable", [], False, None
            if resolved_group_id is not None and row_cid != resolved_group_id:
                return "unavailable", [], False, None
            occurred_at = _parse_create_time_utc(row.get("createTime"))
            if occurred_at is None:
                return "unavailable", [], False, None
            if occurred_at < start_utc or occurred_at > end_utc:
                continue

            raw_sender = row.get("sender")
            if isinstance(raw_sender, str) and raw_sender.strip():
                sender = _clean_text(raw_sender, max_len=MAX_SENDER_CHARS)
            elif row.get("sendType") == "robot":
                sender = "机器人"
            else:
                sender = "成员"

            hits.append(MessageSearchHit(
                open_message_id=msg_id,
                open_conversation_id=row_cid,
                conversation_title=conv_title,
                single_chat=single_chat,
                occurred_at=occurred_at,
                sender=sender,
                snippet=_extract_snippet(row.get("content")),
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
    seen_keys: set[tuple[str, str]] = set()
    collected: list[MessageSearchHit] = []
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
            if collected:
                complete = False
                break
            return MessageSearchResult("unavailable")

        parse_status, page_hits, has_more, next_cursor = _parse_message_search_page(
            payloads,
            resolved_group_id=resolved_group_id,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        if parse_status != "ok":
            # Cross-conversation leak or malformed payload fails closed and drops partial hits.
            return MessageSearchResult("unavailable")

        added = 0
        for hit in page_hits:
            key = (hit.open_conversation_id, hit.open_message_id)
            if key not in seen_keys:
                seen_keys.add(key)
                collected.append(hit)
                added += 1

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

    if isinstance(sender_name, str) and sender_name.strip():
        sender_cf = sender_name.strip().casefold()
        collected = [hit for hit in collected if sender_cf in hit.sender.casefold()]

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
