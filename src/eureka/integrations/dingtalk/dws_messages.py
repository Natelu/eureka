"""C07 historical group message retrieval over employee-scoped DWS IM Messages MCP."""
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
MESSAGE_PAGE_SIZE = 20
MESSAGE_PAGE_BUDGET = 3
MAX_MESSAGE_HISTORY_DAYS = 14
MAX_SENDER_CHARS = 40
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
