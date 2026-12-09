"""Static tool registry for the controlled Agent Loop.

Every tool executes through the existing Tool Gateway functions with the requester's own
delegated grant. Tools are statically registered (no dynamic plugins); the set exposed to
the model is `static configuration ∩ the employee's current admissions`.

Opaque upstream identifiers (openMessageId, nodeId, blockId) never reach the model. The
harness hands out short per-task handles (`m1`, `d1`, `h1`) and only accepts handles it
issued itself, so the model cannot fabricate or replay foreign resource IDs.

Write tools never execute inside the loop: they validate the proposal and return a terminal
handoff object for the existing confirmation-card pipeline.
"""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from eureka.integrations.dingtalk.dws_docs import (
    MAX_DOC_CONTENT_CHARS,
    MAX_SEARCHABLE_TEXT_CHARS,
    extract_doc_keyword_matches,
)
from eureka.tasks.calendar_read_reply import format_calendar_reply
from eureka.tasks.contact_read_reply import format_contact_reply
from eureka.tasks.group_messages_reply import format_unread_chats_reply
from eureka.tasks.group_read_reply import format_group_reply
from eureka.tasks.todo_read_reply import format_todo_reply
from eureka.tools.calendar_tools import (
    CALENDAR_MANAGE,
    CALENDAR_MEETING_PROPOSE,
    CALENDAR_MEETING_PROPOSE_WITH_BATCH,
    CALENDAR_PROPOSE,
    CALENDAR_PROPOSE_WITH_BATCH,
    CALENDAR_RANGE,
)
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH
from eureka.tools.gateway_calendar import read_calendar_range
from eureka.tools.gateway_contacts import search_org_contacts
from eureka.tools.gateway_documents import (
    list_my_doc_nodes,
    list_my_doc_permissions,
    list_my_doc_versions,
    read_my_doc,
    read_my_doc_by_query,
    search_my_docs,
)
from eureka.tools.gateway_groups import search_visible_groups
from eureka.tools.gateway_messages import (
    fetch_messages_by_ids,
    list_unread_chats,
    read_group_messages,
    read_thread_replies,
    search_messages,
)
from eureka.tools.gateway_todo import read_todo_list
from eureka.tools.group_tools import CHAT_INBOX, GROUP_MESSAGES, GROUP_SEARCH, MESSAGE_SEARCH, MY_MENTIONS, UNREAD_CHATS
from eureka.tools.profile_tools import CONTACT_SEARCH
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.tools.todo_tools import TODO_LIST, TODO_MANAGE, TODO_PROPOSE, TODO_PROPOSE_WITH_BATCH

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_LABEL_CHARS = 30
MAX_HANDLE_REFS_PER_CALL = 10
MAX_RENDERED_ITEMS = 40
MAX_SECTION_CHARS = 6000
OUTLINE_MAX_DEPTH = 3

READ = "read"
WRITE = "write"


@dataclass(frozen=True)
class ToolOutcome:
    status: str
    text: str = field(default="", repr=False)
    terminal: object | None = field(default=None, repr=False)


@dataclass(frozen=True)
class LoopTool:
    name: str
    kind: str
    schema: dict = field(repr=False)
    run: Callable = field(repr=False)
    label: Callable = field(repr=False)


@dataclass(frozen=True)
class MessageHandle:
    message_id: str
    conversation_id: str = ""
    thread_id: str = ""


@dataclass(frozen=True)
class DocHandle:
    target: str  # nodeId or verified alidocs URL returned by the gateway
    name: str = ""
    url: str = ""
    is_folder: bool = False


@dataclass(frozen=True)
class SectionHandle:
    doc: DocHandle
    block_id: str
    title: str = ""


class Handles:
    """Per-task opaque handle table; only handles issued here are accepted back."""

    def __init__(self):
        self._items: dict[str, object] = {}
        self._reverse: dict[tuple[str, object], str] = {}
        self._counters: dict[str, int] = {}

    def issue(self, prefix: str, value) -> str:
        key = (prefix, value)
        if key in self._reverse:
            return self._reverse[key]
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        ref = f"{prefix}{self._counters[prefix]}"
        self._items[ref] = value
        self._reverse[key] = ref
        return ref

    def resolve(self, ref, prefix: str, kind: type):
        if not isinstance(ref, str) or not ref.strip().startswith(prefix):
            return None
        value = self._items.get(ref.strip())
        return value if isinstance(value, kind) else None


@dataclass
class LoopToolContext:
    conn: object = field(repr=False)
    oauth: object = field(repr=False)
    lease: object = field(repr=False)
    credential_ref: object = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    resolve_write: Callable[[ToolProposal], object | None] = field(repr=False)
    dws_mcp: object = field(default=None, repr=False)
    calendar_actor: str | None = field(default=None, repr=False)
    todo_pilot: object = field(default=None, repr=False)
    todo_mcp: object = field(default=None, repr=False)
    calendar_enabled: bool = False
    calendar_write_enabled: bool = False
    meeting_invite_enabled: bool = False
    form_card_enabled: bool = False
    todo_read_enabled: bool = False
    todo_write_enabled: bool = False
    todo_manage_enabled: bool = False
    contact_search_enabled: bool = False
    group_search_enabled: bool = False
    group_messages_enabled: bool = False
    doc_search_enabled: bool = False
    handles: Handles = field(default_factory=Handles, repr=False)


def _short(value, limit: int = MAX_LABEL_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _ts(value: datetime | None, fmt: str = "%m-%d %H:%M") -> str:
    if not isinstance(value, datetime):
        return "--"
    return value.astimezone(SHANGHAI).strftime(fmt)


def _span(proposal: ToolProposal) -> str:
    if proposal.start_date is None:
        return ""
    if proposal.end_date is None or proposal.start_date == proposal.end_date:
        return proposal.start_date.isoformat()
    return f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}"


def _parse(tool: ModelTool, args: dict) -> ToolProposal:
    if tool.parse_arguments is None:
        raise ValueError("tool has no argument parser")
    return tool.parse_arguments(args)


def _invalid(reason: str) -> ToolOutcome:
    return ToolOutcome("invalid_arguments", f"参数无效：{reason}。请修正参数后重试，或直接向用户说明。")


def _denied_text(status: str) -> str:
    if status == "unavailable":
        return "上游服务暂时不可用，本次未取得数据。"
    return "该查询缺少有效的个人授权或未获准，未取得任何数据。"


# ---------- existing single-step tools reused inside the loop ----------

def _run_calendar(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(CALENDAR_RANGE, args)
    result = read_calendar_range(ctx.conn, ctx.oauth, ctx.lease, proposal.start_date, proposal.end_date,
                                 pilot_actor=ctx.calendar_actor)
    authorized = result.status in {"ok", "no_match", "partial"} and ctx.grant_is_current()
    text = format_calendar_reply(result, authorized=authorized, date_range=(proposal.start_date, proposal.end_date))
    return ToolOutcome(result.status if authorized else "denied", text)


def _run_todo(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(TODO_LIST, args)
    result = read_todo_list(
        ctx.conn, ctx.oauth, ctx.lease, is_done=proposal.todo_is_done,
        pilot_actor=ctx.todo_pilot.actor if ctx.todo_pilot else None,
        todo_mcp=ctx.todo_mcp, dws_mcp=ctx.dws_mcp if ctx.contact_search_enabled else None,
    )
    authorized = result.status in {"ok", "no_match", "partial"} and ctx.grant_is_current()
    text = format_todo_reply(result, authorized=authorized, is_done=proposal.todo_is_done)
    return ToolOutcome(result.status if authorized else "denied", text)


def _run_contacts(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(CONTACT_SEARCH, args)
    name = proposal.contact_query or ""
    if not name:
        return _invalid("缺少姓名")
    result = search_org_contacts(ctx.conn, ctx.oauth, ctx.lease, name, dws_mcp=ctx.dws_mcp)
    authorized = result.status in {"resolved", "clarify", "no_match", "partial"} and ctx.grant_is_current()
    text = format_contact_reply(result, authorized=authorized, query_name=name)
    return ToolOutcome(result.status if authorized else "denied", text)


def _run_group_search(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(GROUP_SEARCH, args)
    if not proposal.group_query:
        return _invalid("缺少群名")
    result = search_visible_groups(ctx.conn, ctx.oauth, ctx.lease, proposal.group_query,
                                   dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    authorized = result.status in {"resolved", "clarify", "no_match", "partial"} and ctx.grant_is_current()
    text = format_group_reply(result, authorized=authorized, enabled=True)
    return ToolOutcome(result.status if authorized else "denied", text)


def _run_unread(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(UNREAD_CHATS, args)
    outcome = list_unread_chats(ctx.conn, ctx.oauth, ctx.lease, count=proposal.unread_count,
                                exclude_muted=proposal.unread_exclude_muted,
                                dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    authorized = outcome.status in {"ok", "no_match"} and ctx.grant_is_current()
    text = format_unread_chats_reply(outcome, authorized=authorized)
    return ToolOutcome(outcome.status if authorized else "denied", text)


def _group_status_text(outcome) -> str | None:
    label = outcome.group_name or "该群"
    if outcome.status in ("denied", "unavailable"):
        return _denied_text(outcome.status)
    if outcome.status == "group_not_found":
        return f"在用户可见的内部群中未找到「{label}」。"
    if outcome.status in ("clarify_group", "group_partial"):
        names = "、".join(c.label for c in outcome.group_candidates[:10])
        return f"「{label}」匹配到多个群：{names}。请向用户确认完整群名，或用完整群名重试。"
    return None


def _run_group_messages(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(GROUP_MESSAGES, args)
    if not proposal.group_query or proposal.start_date is None or proposal.end_date is None:
        return _invalid("需要群名与日期范围")
    outcome = read_group_messages(ctx.conn, ctx.oauth, ctx.lease, proposal.group_query,
                                  proposal.start_date, proposal.end_date,
                                  dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    special = _group_status_text(outcome)
    if special is not None:
        return ToolOutcome(outcome.status, special)
    messages = outcome.messages
    if not messages:
        return ToolOutcome("no_match", f"群「{outcome.group_name}」在 {_span(proposal)} 没有历史消息（北京时间）。")
    shown = messages[-MAX_RENDERED_ITEMS:]
    lines = [f"群「{outcome.group_name}」{_span(proposal)} 的历史消息（北京时间，共取得 {len(messages)} 条"
             + ("，结果不完整" if outcome.status == "partial" else "")
             + (f"，以下为最近 {len(shown)} 条" if len(shown) < len(messages) else "") + "）："]
    for ev in shown:
        ref = ctx.handles.issue("m", MessageHandle(ev.resource_ref))
        lines.append(f"[{ref}] {_ts(ev.occurred_at)} {ev.title or '成员'}：{ev.snippet}")
    return ToolOutcome(outcome.status, "\n".join(lines))


def _run_message_search(ctx: LoopToolContext, args: dict, *, mentions_only: bool) -> ToolOutcome:
    proposal = _parse(MY_MENTIONS if mentions_only else MESSAGE_SEARCH, args)
    if not mentions_only and not proposal.message_keyword:
        return _invalid("缺少搜索关键词")
    outcome = search_messages(
        ctx.conn, ctx.oauth, ctx.lease, None if mentions_only else proposal.message_keyword,
        group_name=proposal.group_query, sender_name=None if mentions_only else proposal.message_sender,
        start_date=proposal.start_date, end_date=proposal.end_date,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    special = _group_status_text(outcome)
    if special is not None:
        return ToolOutcome(outcome.status, special)
    span = ""
    if outcome.date_range:
        start, end = outcome.date_range
        span = start.isoformat() if start == end else f"{start.isoformat()} 至 {end.isoformat()}"
    subject = "@ 用户本人的消息" if mentions_only else f"包含「{outcome.keyword}」的消息"
    if not outcome.hits:
        return ToolOutcome("no_match", f"{span} 未找到{subject}（北京时间）。")
    shown = outcome.hits[:MAX_RENDERED_ITEMS]
    lines = [f"{span} 找到 {len(outcome.hits)} 条{subject}"
             + ("（结果不完整）" if outcome.status == "partial" else "") + "："]
    for hit in shown:
        ref = ctx.handles.issue("m", MessageHandle(hit.open_message_id, hit.open_conversation_id, hit.thread_id))
        where = "单聊" if hit.single_chat else f"群「{hit.conversation_title or '未命名'}」"
        topic = "（话题消息，可读取回复）" if hit.thread_id else ""
        lines.append(f"[{ref}] {_ts(hit.occurred_at)} · {where} · {hit.sender or '成员'}：{hit.snippet}{topic}")
    return ToolOutcome(outcome.status, "\n".join(lines))


def _doc_line(ctx: LoopToolContext, item) -> str:
    handle = DocHandle(item.node_id, item.name, item.doc_url, item.node_type == "folder")
    ref = ctx.handles.issue("d", handle)
    updated = f"，更新于 {_ts(item.updated_at, '%Y-%m-%d')}" if item.updated_at else ""
    link = f"，链接 {item.doc_url}" if item.doc_url else ""
    return f"[{ref}] 《{item.name}》（{item.type_label}{updated}{link}）"


def _run_doc_search(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(DOC_SEARCH, args)
    outcome = search_my_docs(ctx.conn, ctx.oauth, ctx.lease, proposal.doc_query,
                             extensions=proposal.doc_extensions or None, recent_mode=proposal.doc_recent_mode,
                             dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if outcome.status in ("denied", "unavailable"):
        return ToolOutcome(outcome.status, _denied_text(outcome.status))
    subject = f"与「{outcome.keyword}」相关的文档" if outcome.keyword else (
        "最近编辑的文档" if outcome.recent_mode == "edited" else "最近访问的文档")
    if not outcome.items:
        return ToolOutcome("no_match", f"未找到{subject}。")
    lines = [f"找到 {len(outcome.items)} 个{subject}" + ("（结果不完整）" if outcome.status == "partial" else "") + "："]
    lines.extend(_doc_line(ctx, item) for item in outcome.items[:MAX_RENDERED_ITEMS])
    lines.append("可用 read_doc_outline / read_doc_by_ref 按编号继续阅读。")
    return ToolOutcome(outcome.status, "\n".join(lines))


def _render_keyword_matches(keyword: str, matches) -> list[str]:
    if not matches:
        return [f"文档中未找到「{keyword}」。"]
    lines = [f"文档中「{keyword}」的匹配片段（{len(matches)} 处）："]
    for match in matches:
        page = f"[第 {match.page_number} 页] " if match.page_number else ""
        lines.append(f"- {page}{match.snippet}")
    return lines


def _doc_status_text(status: str, name: str = "") -> str:
    label = f"《{name}》" if name else "该文档"
    return {
        "unsupported_type": f"{label}的文件类型暂不支持读取正文（支持在线文档、PDF、Word、TXT、Markdown）。",
        "file_too_large": f"{label}文件过大，超出单次读取上限。",
        "empty_text": f"{label}没有可提取的文本（可能是扫描件或纯图片）。",
        "not_found": f"{label}不存在或已不可见。",
        "no_match": "没有找到匹配的文档。",
    }.get(status, _denied_text(status))


def _run_doc_read(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(DOC_READ, args)
    outcome = read_my_doc_by_query(ctx.conn, ctx.oauth, ctx.lease, proposal.doc_query,
                                   content_keyword=proposal.doc_content_keyword,
                                   dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if outcome.status == "clarify":
        lines = [f"「{outcome.query}」匹配到多篇文档，请选择编号后用 read_doc_by_ref 读取，或向用户确认："]
        lines.extend(_doc_line(ctx, item) for item in outcome.candidates[:MAX_RENDERED_ITEMS])
        return ToolOutcome("clarify", "\n".join(lines))
    doc = outcome.doc
    if outcome.status != "ok":
        if doc is not None and outcome.status not in ("denied", "unavailable"):
            return ToolOutcome(outcome.status, _doc_line(ctx, doc) + "\n" + _doc_status_text(outcome.status, doc.name))
        return ToolOutcome(outcome.status, _doc_status_text(outcome.status))
    lines = [_doc_line(ctx, doc) if doc is not None else "文档："]
    if outcome.content_keyword:
        lines.extend(_render_keyword_matches(outcome.content_keyword, outcome.keyword_matches))
    else:
        lines.append(outcome.content)
        if outcome.truncated:
            lines.append("（正文已截断；可用 read_doc_outline 查看目录后按章节读取，或用 keyword 定位片段）")
    return ToolOutcome("ok", "\n".join(lines))


def _run_write(tool: ModelTool, ctx: LoopToolContext, args: dict) -> ToolOutcome:
    proposal = _parse(tool, args)
    terminal = ctx.resolve_write(proposal)
    if terminal is None:
        return ToolOutcome("write_rejected", "该写入提议缺少必要信息或未获准，未生成确认草稿。请向用户说明或补充信息。")
    return ToolOutcome("handoff", terminal=terminal)


# ---------- loop-only deep-dive tools (previously internal Gateway channels) ----------

def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False},
    }}


def _only_keys(args: dict, allowed: set[str]) -> None:
    if not isinstance(args, dict) or not set(args).issubset(allowed):
        raise ValueError("包含未定义的参数")


def _run_fetch_messages(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"message_refs"})
    refs = args.get("message_refs")
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_HANDLE_REFS_PER_CALL:
        return _invalid(f"message_refs 需为 1-{MAX_HANDLE_REFS_PER_CALL} 个消息编号")
    handles = [ctx.handles.resolve(ref, "m", MessageHandle) for ref in refs]
    if any(h is None for h in handles):
        return _invalid("包含本次对话未出现过的消息编号")
    outcome = fetch_messages_by_ids(ctx.conn, ctx.oauth, ctx.lease, [h.message_id for h in handles],
                                    dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if outcome.status in ("denied", "unavailable"):
        return ToolOutcome(outcome.status, _denied_text(outcome.status))
    if not outcome.messages:
        return ToolOutcome("no_match", "这些消息已不可见或已被撤回。")
    lines = ["消息详情（北京时间）："]
    for msg in outcome.messages:
        ref = ctx.handles.issue("m", MessageHandle(msg.open_message_id, msg.open_conversation_id, msg.thread_id))
        lines.append(f"[{ref}] {_ts(msg.occurred_at)} {msg.sender or '成员'}：{msg.content}")
        if msg.quoted_content:
            lines.append(f"    ↳ 引用 {msg.quoted_sender or '成员'}：{msg.quoted_content}")
        if msg.thread_id:
            lines.append("    （话题消息，可用 read_thread_replies 读取回复）")
    if outcome.missing_ids:
        lines.append(f"另有 {len(outcome.missing_ids)} 条消息不可见或已撤回。")
    return ToolOutcome(outcome.status, "\n".join(lines))


def _run_thread_replies(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"message_ref"})
    handle = ctx.handles.resolve(args.get("message_ref"), "m", MessageHandle)
    if handle is None:
        return _invalid("消息编号无效或未在本次对话中出现")
    if handle.conversation_id and handle.thread_id:
        outcome = read_thread_replies(ctx.conn, ctx.oauth, ctx.lease, conversation_id=handle.conversation_id,
                                      thread_id=handle.thread_id, dws_mcp=ctx.dws_mcp,
                                      credential_ref=ctx.credential_ref)
    else:
        outcome = read_thread_replies(ctx.conn, ctx.oauth, ctx.lease, root_message_id=handle.message_id,
                                      dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if outcome.status in ("denied", "unavailable"):
        return ToolOutcome(outcome.status, _denied_text(outcome.status))
    if outcome.status == "not_thread":
        return ToolOutcome("not_thread", "该消息不是话题消息，没有回复列表。")
    if not outcome.replies:
        return ToolOutcome("no_match", "该话题暂无回复。")
    shown = outcome.replies[:MAX_RENDERED_ITEMS]
    lines = [f"话题回复（共取得 {len(outcome.replies)} 条" + ("，结果不完整" if outcome.status == "partial" else "") + "）："]
    for reply in shown:
        ref = ctx.handles.issue("m", MessageHandle(reply.open_message_id, reply.open_conversation_id, reply.thread_id))
        lines.append(f"[{ref}] {_ts(reply.occurred_at)} {reply.sender or '成员'}：{reply.content}")
    return ToolOutcome(outcome.status, "\n".join(lines))


def _doc_handle(ctx: LoopToolContext, args: dict) -> DocHandle | None:
    handle = ctx.handles.resolve(args.get("doc_ref"), "d", DocHandle)
    return handle if handle is not None and not handle.is_folder else None


def _run_doc_by_ref(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"doc_ref", "keyword", "history_version"})
    handle = _doc_handle(ctx, args)
    if handle is None:
        return _invalid("文档编号无效、是文件夹或未在本次对话中出现")
    keyword = args.get("keyword")
    if keyword is not None and (not isinstance(keyword, str) or not keyword.strip() or len(keyword.strip()) > 64
                                or not keyword.strip().isprintable()):
        return _invalid("keyword 需为 1-64 个可见字符")
    version = args.get("history_version")
    if version is not None and (type(version) is not int or version < 0):
        return _invalid("history_version 需为非负整数")
    budget = MAX_SEARCHABLE_TEXT_CHARS if keyword else MAX_DOC_CONTENT_CHARS
    result = read_my_doc(ctx.conn, ctx.oauth, ctx.lease, handle.target, dws_mcp=ctx.dws_mcp,
                         credential_ref=ctx.credential_ref, max_chars=budget, history_version=version)
    title = result.title or handle.name
    if result.status != "ok":
        return ToolOutcome(result.status, _doc_status_text(result.status, title))
    head = f"《{title}》" + (f"（历史版本 {version}）" if version is not None else "") + (
        f" 链接 {result.doc_url or handle.url}" if (result.doc_url or handle.url) else "")
    lines = [head]
    if keyword:
        matches = extract_doc_keyword_matches(result.content, keyword.strip(), pdf_pages=result.pdf_pages)
        lines.extend(_render_keyword_matches(keyword.strip(), matches))
    else:
        lines.append(result.content)
        if result.truncated:
            lines.append("（正文已截断；可用 read_doc_outline 按章节读取，或用 keyword 定位片段）")
    return ToolOutcome("ok", "\n".join(lines))


def _run_doc_outline(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"doc_ref"})
    handle = _doc_handle(ctx, args)
    if handle is None:
        return _invalid("文档编号无效、是文件夹或未在本次对话中出现")
    result = read_my_doc(ctx.conn, ctx.oauth, ctx.lease, handle.target, dws_mcp=ctx.dws_mcp,
                         credential_ref=ctx.credential_ref, scope="outline", max_depth=OUTLINE_MAX_DEPTH)
    title = result.title or handle.name
    if result.status != "ok":
        hint = "" if result.status in ("denied", "unavailable") else "（PDF/Word 等文件没有目录，可用 read_doc_by_ref 加 keyword 定位）"
        return ToolOutcome(result.status, _doc_status_text(result.status, title) + hint)
    if not result.outline:
        return ToolOutcome("no_match", f"《{title}》没有可用的标题目录，可用 read_doc_by_ref 读取正文。")
    lines = [f"《{title}》目录（用 read_doc_section 按编号读取章节）："]
    for heading in result.outline[:MAX_RENDERED_ITEMS * 2]:
        ref = ctx.handles.issue("h", SectionHandle(handle, heading.block_id, heading.text))
        indent = "  " * max(0, heading.level - 1)
        lines.append(f"{indent}[{ref}] {heading.text}")
    return ToolOutcome("ok", "\n".join(lines))


def _run_doc_section(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"section_ref"})
    section = ctx.handles.resolve(args.get("section_ref"), "h", SectionHandle)
    if section is None:
        return _invalid("章节编号无效或未在本次对话中出现")
    result = read_my_doc(ctx.conn, ctx.oauth, ctx.lease, section.doc.target, dws_mcp=ctx.dws_mcp,
                         credential_ref=ctx.credential_ref, scope="section", start_block_id=section.block_id,
                         max_chars=MAX_SECTION_CHARS)
    if result.status != "ok":
        return ToolOutcome(result.status, _doc_status_text(result.status, section.doc.name))
    text = result.content.strip() or "（该章节没有正文）"
    head = f"《{section.doc.name}》章节「{section.title}」" + (f" 链接 {section.doc.url}" if section.doc.url else "")
    return ToolOutcome("ok", f"{head}\n{text}" + ("\n（章节内容已截断）" if result.truncated else ""))


def _run_doc_versions(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"doc_ref"})
    handle = _doc_handle(ctx, args)
    if handle is None:
        return _invalid("文档编号无效、是文件夹或未在本次对话中出现")
    result = list_my_doc_versions(ctx.conn, ctx.oauth, ctx.lease, handle.target,
                                  dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if result.status in ("denied", "unavailable"):
        return ToolOutcome(result.status, _denied_text(result.status))
    if not result.versions:
        return ToolOutcome("no_match", f"《{handle.name}》没有可查询的历史版本。")
    lines = [f"《{handle.name}》历史版本（可用 read_doc_by_ref 的 history_version 读取）："]
    for v in result.versions[:MAX_RENDERED_ITEMS]:
        when = _ts(v.updated_at or v.created_at, "%Y-%m-%d %H:%M")
        lines.append(f"- 版本 {v.version}（{v.version_type or '保存'}，{when}）")
    return ToolOutcome(result.status, "\n".join(lines))


def _run_doc_permissions(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"doc_ref"})
    handle = _doc_handle(ctx, args)
    if handle is None:
        return _invalid("文档编号无效、是文件夹或未在本次对话中出现")
    result = list_my_doc_permissions(ctx.conn, ctx.oauth, ctx.lease, handle.target,
                                     dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if result.status in ("denied", "unavailable"):
        return ToolOutcome(result.status, _denied_text(result.status))
    if not result.permissions:
        return ToolOutcome("no_match", f"《{handle.name}》没有可见的协作者信息。")
    total = f"共 {result.total_count} 位，" if result.total_count is not None else ""
    lines = [f"《{handle.name}》协作者（{total}以下为可见部分）："]
    for p in result.permissions[:MAX_RENDERED_ITEMS]:
        lines.append(f"- {p.name or '成员'}：{p.role}" + ("（外部）" if p.outer else ""))
    return ToolOutcome(result.status, "\n".join(lines))


def _run_doc_folder(ctx: LoopToolContext, args: dict) -> ToolOutcome:
    _only_keys(args, {"folder_ref"})
    folder_id = None
    if args.get("folder_ref") is not None:
        folder = ctx.handles.resolve(args.get("folder_ref"), "d", DocHandle)
        if folder is None or not folder.is_folder:
            return _invalid("文件夹编号无效或未在本次对话中出现")
        folder_id = folder.target
    outcome = list_my_doc_nodes(ctx.conn, ctx.oauth, ctx.lease, folder_id=folder_id,
                                dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref)
    if outcome.status in ("denied", "unavailable"):
        return ToolOutcome(outcome.status, _denied_text(outcome.status))
    if not outcome.items:
        return ToolOutcome("no_match", "该位置下没有可见的文档或文件夹。")
    lines = ["目录内容：" + ("（结果不完整）" if outcome.status == "partial" else "")]
    lines.extend(_doc_line(ctx, item) for item in outcome.items[:MAX_RENDERED_ITEMS])
    return ToolOutcome(outcome.status, "\n".join(lines))


_MESSAGE_REF = {"type": "string", "description": "Message handle such as 'm3' returned earlier in this task."}
_DOC_REF = {"type": "string", "description": "Document handle such as 'd2' returned earlier in this task."}

FETCH_MESSAGES = _schema(
    "fetch_messages",
    "Read the full content (and quoted message) of up to 10 messages by their handles (m1, m2, ...) returned "
    "by earlier message tools in this task. Use to expand truncated search snippets before summarizing.",
    {"message_refs": {"type": "array", "items": _MESSAGE_REF, "minItems": 1, "maxItems": MAX_HANDLE_REFS_PER_CALL}},
    ["message_refs"],
)
THREAD_REPLIES = _schema(
    "read_thread_replies",
    "Read the replies under a topic/thread message by its handle (from earlier message tools in this task).",
    {"message_ref": _MESSAGE_REF}, ["message_ref"],
)
DOC_BY_REF = _schema(
    "read_doc_by_ref",
    "Read a document returned earlier in this task by its handle (d1, d2, ...). Optional `keyword` ('词A|词B') "
    "returns matching passages (with PDF page numbers) instead of the body; optional `history_version` reads an "
    "older version listed by list_doc_versions.",
    {"doc_ref": _DOC_REF,
     "keyword": {"type": "string", "description": "OPTIONAL in-document search term, 1-64 chars."},
     "history_version": {"type": "integer", "description": "OPTIONAL historical version number."}},
    ["doc_ref"],
)
DOC_OUTLINE = _schema(
    "read_doc_outline",
    "List the heading outline of a long online document (adoc) by its handle; returns section handles (h1, h2, ...).",
    {"doc_ref": _DOC_REF}, ["doc_ref"],
)
DOC_SECTION = _schema(
    "read_doc_section",
    "Read one section of an online document by a section handle returned by read_doc_outline.",
    {"section_ref": {"type": "string", "description": "Section handle such as 'h4'."}}, ["section_ref"],
)
DOC_VERSIONS = _schema(
    "list_doc_versions", "List historical versions of a document by its handle.", {"doc_ref": _DOC_REF}, ["doc_ref"],
)
DOC_PERMISSIONS = _schema(
    "list_doc_permissions", "List collaborators and their roles on a document by its handle.",
    {"doc_ref": _DOC_REF}, ["doc_ref"],
)
DOC_FOLDER = _schema(
    "list_doc_folder",
    "List documents and sub-folders in a folder (folder handle from earlier results) or in the requester's "
    "'My Docs' root when folder_ref is omitted.",
    {"folder_ref": {"type": "string", "description": "OPTIONAL folder handle such as 'd5'."}}, [],
)


def _label_of(proposal_label: Callable[[dict], str]) -> Callable[[dict], str]:
    def label(args: dict) -> str:
        try:
            return proposal_label(args)
        except Exception:  # labels are cosmetic; never let them break execution
            return "查询办公数据"
    return label


def build_registry(ctx: LoopToolContext) -> dict[str, LoopTool]:
    tools: list[LoopTool] = []

    def add(name, kind, schema, run, label):
        tools.append(LoopTool(name, kind, schema, run, _label_of(label)))

    if ctx.contact_search_enabled:
        add(CONTACT_SEARCH.name, READ, CONTACT_SEARCH.function_schema(), _run_contacts,
            lambda a: f"查询通讯录：{_short(a.get('name'))}")
    if ctx.group_search_enabled:
        add(GROUP_SEARCH.name, READ, GROUP_SEARCH.function_schema(), _run_group_search,
            lambda a: f"查询内部群：{_short(a.get('name') or a.get('group_name'))}")
    if ctx.group_messages_enabled:
        add(GROUP_MESSAGES.name, READ, GROUP_MESSAGES.function_schema(), _run_group_messages,
            lambda a: f"读取群消息：{_short(a.get('group_name'))}")
        add(MESSAGE_SEARCH.name, READ, MESSAGE_SEARCH.function_schema(),
            lambda c, a: _run_message_search(c, a, mentions_only=False),
            lambda a: f"搜索消息：「{_short(a.get('keyword'))}」")
        add(CHAT_INBOX.name, READ, CHAT_INBOX.function_schema(),
            lambda c, a: (
                _run_message_search(c, {k: v for k, v in a.items() if k != "kind"}, mentions_only=True)
                if isinstance(a, dict) and a.get("kind") == "mentions"
                else _run_unread(c, {k: v for k, v in a.items() if k != "kind"})
                if isinstance(a, dict) and a.get("kind") == "unread"
                else _invalid("kind 必须为 mentions 或 unread")
            ),
            lambda a: "查询 @ 我的消息" if isinstance(a, dict) and a.get("kind") == "mentions" else "查询未读会话")
        add("fetch_messages", READ, FETCH_MESSAGES, _run_fetch_messages, lambda a: "读取消息详情")
        add("read_thread_replies", READ, THREAD_REPLIES, _run_thread_replies, lambda a: "读取话题回复")
    if ctx.doc_search_enabled:
        add(DOC_SEARCH.name, READ, DOC_SEARCH.function_schema(), _run_doc_search,
            lambda a: f"搜索文档：「{_short(a.get('keyword'))}」" if a.get("keyword") else "查询最近文档")
        add(DOC_READ.name, READ, DOC_READ.function_schema(), _run_doc_read,
            lambda a: (f"在文档中检索：「{_short(a.get('keyword'))}」" if a.get("keyword")
                       else f"读取文档：{_short(a.get('query'))}"))
        add("read_doc_by_ref", READ, DOC_BY_REF, _run_doc_by_ref,
            lambda a: f"在文档中检索：「{_short(a.get('keyword'))}」" if a.get("keyword") else "读取文档正文")
        add("read_doc_outline", READ, DOC_OUTLINE, _run_doc_outline, lambda a: "读取文档目录")
        add("read_doc_section", READ, DOC_SECTION, _run_doc_section, lambda a: "读取文档章节")
        add("list_doc_versions", READ, DOC_VERSIONS, _run_doc_versions, lambda a: "查询文档历史版本")
        add("list_doc_permissions", READ, DOC_PERMISSIONS, _run_doc_permissions, lambda a: "查询文档协作者")
        add("list_doc_folder", READ, DOC_FOLDER, _run_doc_folder, lambda a: "浏览文档目录")
    if ctx.calendar_enabled:
        add(CALENDAR_RANGE.name, READ, CALENDAR_RANGE.function_schema(), _run_calendar,
            lambda a: f"查询日程：{_short(a.get('start_date'))}")
    if ctx.todo_read_enabled:
        add(TODO_LIST.name, READ, TODO_LIST.function_schema(), _run_todo, lambda a: "查询待办")
    if ctx.calendar_write_enabled:
        if ctx.meeting_invite_enabled:
            propose = CALENDAR_MEETING_PROPOSE_WITH_BATCH if ctx.form_card_enabled else CALENDAR_MEETING_PROPOSE
        else:
            propose = CALENDAR_PROPOSE_WITH_BATCH if ctx.form_card_enabled else CALENDAR_PROPOSE
        for tool in (propose, CALENDAR_MANAGE):
            add(tool.name, WRITE, tool.function_schema(),
                (lambda t: lambda c, a: _run_write(t, c, a))(tool), lambda a: "生成日程确认草稿")
    if ctx.todo_write_enabled:
        todo_propose = TODO_PROPOSE_WITH_BATCH if ctx.form_card_enabled else TODO_PROPOSE
        add(todo_propose.name, WRITE, todo_propose.function_schema(),
            (lambda t: lambda c, a: _run_write(t, c, a))(todo_propose), lambda a: "生成待办确认草稿")
        if ctx.todo_manage_enabled:
            add(TODO_MANAGE.name, WRITE, TODO_MANAGE.function_schema(),
                lambda c, a: _run_write(TODO_MANAGE, c, a), lambda a: "生成待办变更确认草稿")
    return {tool.name: tool for tool in tools}


class LoopToolRegistry:
    """Adapter used by the harness: schemas, labels and guarded execution."""

    def __init__(self, ctx: LoopToolContext):
        self._ctx = ctx
        self._tools = build_registry(ctx)

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def schemas(self) -> list[dict]:
        return [tool.schema for tool in self._tools.values()]

    def has_writes(self) -> bool:
        return any(tool.kind == WRITE for tool in self._tools.values())

    def is_write(self, name: str) -> bool:
        tool = self._tools.get(name)
        return tool is not None and tool.kind == WRITE

    def label(self, name: str, args: dict) -> str:
        tool = self._tools.get(name)
        return tool.label(args) if tool is not None else "查询办公数据"

    def execute(self, name: str, args: dict) -> ToolOutcome:
        tool = self._tools.get(name)
        if tool is None:
            return ToolOutcome("unknown_tool", "该工具不存在或当前未获准，请改用可用工具。")
        try:
            return tool.run(self._ctx, args)
        except ValueError as exc:
            return _invalid(_short(str(exc), 80) or "参数校验失败")
