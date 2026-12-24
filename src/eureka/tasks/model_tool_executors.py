"""Execute admitted model proposals with the Gateway and private task context."""
from __future__ import annotations

from collections.abc import Callable
from eureka.identity.admission import Admission, actor_admitted
from eureka.ops import detail
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.todo import TodoListResult
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_REPLY
from eureka.tasks.model_read_outcomes import (
    ReadOutcome, calendar_outcome, contact_outcome, doc_read_outcome, doc_search_outcome,
    group_detail_outcome, group_messages_outcome, group_outcome, message_search_outcome,
    notice_outcome, profile_outcome, todo_outcome, unread_chats_outcome,
)
from eureka.tasks.profile_check import read_profile
from eureka.tasks.todo_read_reply import TEMPLATE as TODO_REPLY
from eureka.tools.calendar_tools import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL, CALENDAR_UPDATE_TOOL,
)
from eureka.tasks.todo_filters import filter_todos
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL,
    CALENDAR_TODAY_TOOL,
    CONTACT_SEARCH_TOOL,
    DOC_READ_TOOL,
    DOC_SEARCH_TOOL,
    GROUP_DETAIL_TOOL,
    GROUP_MESSAGES_TOOL,
    GROUP_SEARCH_TOOL,
    MESSAGE_SEARCH_TOOL,
    MY_MENTIONS_TOOL,
    SELF_PROFILE_TOOL,
    TODO_LIST_TOOL,
    UNREAD_CHATS_TOOL,
    build_calendar_batch_create_spec,
    build_todo_batch_create_spec,
    list_unread_chats,
    read_calendar_range,
    read_group_detail,
    read_group_messages,
    read_my_doc_by_query,
    read_todo_list,
    read_today_calendar,
    resolve_calendar_modification,
    resolve_group_meeting_proposal,
    resolve_meeting_proposal,
    resolve_todo_modification,
    search_messages,
    search_my_docs,
    search_org_contacts,
    search_visible_groups,
)
from eureka.tools.todo_tools import TODO_MANAGE_TOOL, TODO_PROPOSE_TOOL
from eureka.tools.gateway_meeting import resolve_solo_calendar_proposal
from eureka.tools.participant_selection import ParticipantClarification
from eureka.tools.gateway_todo import resolve_todo_assignment
from eureka.workplace.entities import Resolution

if TYPE_CHECKING:
    from psycopg import Connection

    from eureka.apps.oauth_callback import OAuthSettings
    from eureka.apps.write_pilot import WritePilot
    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
    from eureka.integrations.dingtalk.todo_mcp import TodoMcpSettings
    from eureka.tasks.ai_card_stream import AICardStreamReporter
    from eureka.tasks.batch_selection import BatchSelectionSpec
    from eureka.tasks.leases import LeasedJob
    from eureka.tools.proposals import ToolProposal


@dataclass(frozen=True)
class ToolCapabilities:
    calendar_enabled: bool
    calendar_write_enabled: bool
    todo_read_enabled: bool
    todo_write_enabled: bool
    todo_manage_enabled: bool
    todo_mcp_enabled: bool
    dws_mcp_enabled: bool
    contact_search_enabled: bool
    group_search_enabled: bool
    group_messages_enabled: bool
    doc_search_enabled: bool
    meeting_invite_enabled: bool
    form_card_enabled: bool
    doc_summary_enabled: bool = False

    @classmethod
    def for_request(cls, principal: Principal, oauth: OAuthSettings | None, *,
                    calendar_actor: Admission, calendar_pilot: WritePilot | None,
                    todo_pilot: WritePilot | None, todo_mcp: TodoMcpSettings | None,
                    dws_mcp: DwsMcpSettings | None, form_card_enabled: bool) -> ToolCapabilities:
        actor = principal.actor
        delegated = (oauth is not None and principal.scope[:2] ==
                     (oauth.binding.tenant_id, oauth.binding.installation_id))
        calendar_write = delegated and calendar_pilot is not None and actor_admitted(actor, calendar_pilot.actor)
        todo_write = delegated and todo_pilot is not None and actor_admitted(actor, todo_pilot.actor)
        todo_access = delegated and todo_mcp is not None and todo_mcp.allows(principal)
        dws_access = delegated and dws_mcp is not None and dws_mcp.allows(principal)
        return cls(
            calendar_enabled=delegated and actor_admitted(actor, calendar_actor),
            calendar_write_enabled=calendar_write,
            todo_read_enabled=todo_write or todo_access or dws_access,
            todo_write_enabled=todo_write,
            todo_manage_enabled=todo_write and dws_access,
            todo_mcp_enabled=todo_access,
            dws_mcp_enabled=dws_access,
            contact_search_enabled=dws_access,
            group_search_enabled=dws_access and dws_mcp.allows_group_search(principal),
            group_messages_enabled=dws_access and dws_mcp.allows_group_messages(principal),
            doc_search_enabled=dws_access and dws_mcp.allows_doc_search(principal),
            doc_summary_enabled=dws_access and dws_mcp.allows_doc_summary(principal),
            meeting_invite_enabled=calendar_write and dws_access,
            form_card_enabled=form_card_enabled,
        )

    def to_planner_kwargs(self) -> dict[str, bool]:
        return {
            "calendar_enabled": self.calendar_enabled,
            "calendar_write_enabled": self.calendar_write_enabled,
            "todo_read_enabled": self.todo_read_enabled,
            "todo_write_enabled": self.todo_write_enabled,
            "todo_manage_enabled": self.todo_manage_enabled,
            "contact_search_enabled": self.contact_search_enabled,
            "group_search_enabled": self.group_search_enabled,
            "group_messages_enabled": self.group_messages_enabled,
            "doc_search_enabled": self.doc_search_enabled,
            "doc_summary_enabled": self.doc_summary_enabled,
            "meeting_invite_enabled": self.meeting_invite_enabled,
            "form_card_enabled": self.form_card_enabled,
        }


@dataclass(frozen=True, repr=False)
class ToolContext:
    conn: Connection
    lease: LeasedJob
    credential_ref: UUID
    cipher: CredentialCipher
    oauth: OAuthSettings | None
    stream: AICardStreamReporter
    caps: ToolCapabilities
    calendar_actor: Admission
    calendar_pilot: WritePilot | None
    todo_pilot: WritePilot | None
    todo_mcp: TodoMcpSettings | None
    dws_mcp: DwsMcpSettings | None
    source_group: str | None = None
    question_cipher: CredentialCipher | None = None
    recent_node_id: str | None = None
    selected_staff: dict = field(default_factory=dict, repr=False)
    received_at: datetime | None = None
    doc_summarizer: object | None = field(default=None, repr=False)
    doc_progress: object | None = field(default=None, repr=False)


from eureka.tasks.agent_outcomes import BatchHandoff, WriteDomain, WriteHandoff

type ToolExecution = tuple[ReadOutcome | WriteHandoff | BatchHandoff | ParticipantClarification, AICardStreamReporter | None]
type ToolExecutor = Callable[[ToolContext, ToolProposal], ToolExecution]


def _wrap_write_resolution(ctx: ToolContext, domain: WriteDomain, pilot: WritePilot,
                           kind: str, content: str | BatchSelectionSpec) -> ToolExecution:
    # The write pipeline owns confirmation cards. No read progress card is started here.
    if kind == "proposal":
        return WriteHandoff(domain, content, ctx.credential_ref, pilot), None
    if kind == "batch":
        return BatchHandoff(content, ctx.credential_ref, pilot), None
    if kind == "clarify_participants" and isinstance(content, ParticipantClarification):
        return content, None
    template = CALENDAR_REPLY if domain == "calendar" else TODO_REPLY
    return notice_outcome(kind, content, ctx.credential_ref, template=template), None


def _exec_calendar_today(ctx: ToolContext, _proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.calendar_enabled:
        return calendar_outcome(CalendarResult("denied"), ctx.credential_ref, None), None
    ctx.stream.start_step("查询本人主日历（今天）")
    cal_res = read_today_calendar(ctx.conn, ctx.oauth, ctx.lease, pilot_actor=ctx.calendar_actor)
    return calendar_outcome(cal_res, ctx.credential_ref, None), ctx.stream


def _exec_calendar_range(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    date_range = (proposal.start_date, proposal.end_date)
    if not ctx.caps.calendar_enabled:
        return calendar_outcome(CalendarResult("denied"), ctx.credential_ref, date_range), None
    span = (proposal.start_date.isoformat()
            if proposal.start_date == proposal.end_date
            else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
    ctx.stream.start_step(f"查询本人主日历（{span}）")
    cal_res = read_calendar_range(
        ctx.conn, ctx.oauth, ctx.lease, proposal.start_date, proposal.end_date,
        pilot_actor=ctx.calendar_actor,
    )
    return calendar_outcome(cal_res, ctx.credential_ref, date_range), ctx.stream


def _exec_calendar_propose(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.calendar_write_enabled or not proposal.calendar_request:
        return profile_outcome("PermissionDenied"), None
    if proposal.calendar_invite_source_group or proposal.calendar_attendee_group_name:
        if proposal.calendar_invite_source_group and ctx.source_group is None:
            return notice_outcome("error", "无法确认原群，请回原群重新引用消息发起全群会议。",
                                  ctx.credential_ref, template=CALENDAR_REPLY), None
        if not (ctx.caps.meeting_invite_enabled and ctx.caps.group_messages_enabled):
            return profile_outcome("PermissionDenied"), None
        group = ({"conversation_id": ctx.source_group} if proposal.calendar_invite_source_group
                 else {"group_name": proposal.calendar_attendee_group_name})
        kind, content = resolve_group_meeting_proposal(
            ctx.conn, ctx.oauth, ctx.lease, proposal.calendar_request,
            extra_attendee_names=proposal.calendar_attendee_names, expected_ref=ctx.credential_ref,
            **({"selected_staff": ctx.selected_staff} if ctx.selected_staff else {}),
            pilot_actor=ctx.calendar_pilot.actor, dws_mcp=ctx.dws_mcp,
            form_card_enabled=ctx.caps.form_card_enabled, **group,
        )
        return _wrap_write_resolution(ctx, "calendar", ctx.calendar_pilot, kind, content)
    if proposal.calendar_attendee_names:
        if not ctx.caps.meeting_invite_enabled:
            return profile_outcome("PermissionDenied"), None
        kind, content = resolve_meeting_proposal(
            ctx.conn, ctx.oauth, ctx.lease, proposal.calendar_request, proposal.calendar_attendee_names, expected_ref=ctx.credential_ref,
            **({"selected_staff": ctx.selected_staff} if ctx.selected_staff else {}),
            pilot_actor=ctx.calendar_pilot.actor, dws_mcp=ctx.dws_mcp,
            form_card_enabled=ctx.caps.form_card_enabled,
        )
        return _wrap_write_resolution(ctx, "calendar", ctx.calendar_pilot, kind, content)
    request_json = resolve_solo_calendar_proposal(
        ctx.conn, ctx.oauth, ctx.lease, proposal.calendar_request,
        pilot_actor=ctx.calendar_pilot.actor, dws_mcp=ctx.dws_mcp, expected_ref=ctx.credential_ref,
    )
    return WriteHandoff("calendar", request_json, ctx.credential_ref, ctx.calendar_pilot), None


def _exec_calendar_batch_create(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not (ctx.caps.calendar_write_enabled and ctx.caps.form_card_enabled and proposal.calendar_batch_create):
        return profile_outcome("PermissionDenied"), None
    spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
    return BatchHandoff(spec, ctx.credential_ref, ctx.calendar_pilot), None


def _exec_calendar_modify(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.calendar_write_enabled or not proposal.calendar_modify:
        return profile_outcome("PermissionDenied"), None
    participants = proposal.calendar_modify.get("action") in {"add_attendees", "remove_attendees"}
    if participants and not (ctx.caps.meeting_invite_enabled and ctx.caps.contact_search_enabled):
        return notice_outcome("error", "当前个人委托尚未准入参会人变更能力。未执行操作。", ctx.credential_ref,
                              template=CALENDAR_REPLY), None
    extra = {"attendee_names": proposal.calendar_attendee_names, "selected_staff": ctx.selected_staff} if participants else {}
    kind, content = resolve_calendar_modification(
        ctx.conn, ctx.oauth, ctx.lease, proposal.calendar_modify,
        pilot_actor=ctx.calendar_pilot.actor, expected_ref=ctx.credential_ref, form_card_enabled=ctx.caps.form_card_enabled, dws_mcp=ctx.dws_mcp,
        **extra,
    )
    return _wrap_write_resolution(ctx, "calendar", ctx.calendar_pilot, kind, content)


def _exec_todo_list(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    due_after, due_before = proposal.todo_due_after, proposal.todo_due_before
    due_range = (due_after, due_before) if (due_after is not None or due_before is not None) else None
    if not ctx.caps.todo_read_enabled:
        return todo_outcome(TodoListResult("denied"), ctx.credential_ref, proposal.todo_is_done, due_range=due_range), None
    ctx.stream.start_step("查询本组织及个人待办")
    extra = {"due_after": due_after, "due_before": due_before} if due_range is not None else {}
    todo_res = read_todo_list(
        ctx.conn, ctx.oauth, ctx.lease, is_done=proposal.todo_is_done,
        pilot_actor=ctx.todo_pilot.actor if ctx.todo_pilot else None,
        todo_mcp=ctx.todo_mcp if ctx.caps.todo_mcp_enabled else None,
        dws_mcp=ctx.dws_mcp if ctx.caps.dws_mcp_enabled else None,
        **extra,
    )
    todo_res, label = filter_todos(todo_res, proposal, ctx.received_at)
    return todo_outcome(todo_res, ctx.credential_ref, proposal.todo_is_done, label, due_range=due_range), ctx.stream


def _exec_todo_propose(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.todo_write_enabled:
        return profile_outcome("PermissionDenied"), None
    if proposal.todo_batch_create:
        if not ctx.caps.form_card_enabled:
            return profile_outcome("PermissionDenied"), None
        spec = build_todo_batch_create_spec(proposal.todo_batch_create)
        return BatchHandoff(spec, ctx.credential_ref, ctx.todo_pilot), None
    if not proposal.todo_subject:
        return profile_outcome("PermissionDenied"), None
    if proposal.todo_assign_source_group or proposal.todo_executor_names:
        if not ctx.caps.contact_search_enabled:
            return profile_outcome("PermissionDenied"), None
        if proposal.todo_assign_source_group and ctx.source_group is None:
            return notice_outcome("error", "无法确认原群，请回原群重新发起全群待办。",
                                  ctx.credential_ref, template=TODO_REPLY), None
        kind, content = resolve_todo_assignment(
            ctx.conn, ctx.oauth, ctx.lease, proposal.todo_subject,
            pilot_actor=ctx.todo_pilot.actor, dws_mcp=ctx.dws_mcp,
            executor_names=proposal.todo_executor_names, include_self=proposal.todo_include_self,
            **({"selected_staff": ctx.selected_staff} if ctx.selected_staff else {}),
            expected_ref=ctx.credential_ref,
            conversation_id=ctx.source_group if proposal.todo_assign_source_group else None,
        )
        return _wrap_write_resolution(ctx, "todo", ctx.todo_pilot, kind, content)
    return WriteHandoff("todo", proposal.todo_subject, ctx.credential_ref, ctx.todo_pilot), None


def _exec_todo_manage(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.todo_manage_enabled or not proposal.todo_manage:
        return profile_outcome("PermissionDenied"), None
    kind, content = resolve_todo_modification(
        ctx.conn, ctx.oauth, ctx.lease, proposal.todo_manage,
        pilot_actor=ctx.todo_pilot.actor, dws_mcp=ctx.dws_mcp,
        form_card_enabled=ctx.caps.form_card_enabled, expected_ref=ctx.credential_ref,
    )
    return _wrap_write_resolution(ctx, "todo", ctx.todo_pilot, kind, content)


def _exec_contact_search(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    query_name = proposal.contact_query or ""
    if not ctx.caps.contact_search_enabled or not query_name:
        return contact_outcome(ContactSearchResult(Resolution("denied")), ctx.credential_ref, query_name), None
    ctx.stream.start_step(f"查询本组织通讯录：{query_name}")
    contact_res = search_org_contacts(
        ctx.conn, ctx.oauth, ctx.lease, query_name,
        dws_mcp=ctx.dws_mcp if ctx.caps.dws_mcp_enabled else None,
    )
    return contact_outcome(contact_res, ctx.credential_ref, query_name), ctx.stream


def _exec_group_search(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.group_search_enabled or not proposal.group_query:
        return profile_outcome("PermissionDenied"), None
    ctx.stream.start_step("查询本组织内部群")
    groups = search_visible_groups(
        ctx.conn, ctx.oauth, ctx.lease, proposal.group_query,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return group_outcome(groups, ctx.credential_ref), ctx.stream


def _exec_group_detail(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.group_messages_enabled or not proposal.group_query:
        return profile_outcome("PermissionDenied"), None
    ctx.stream.start_step(f"查询群详情与成员：{proposal.group_query}")
    detail = read_group_detail(
        ctx.conn, ctx.oauth, ctx.lease, group_name=proposal.group_query,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return group_detail_outcome(detail, ctx.credential_ref), ctx.stream


def _exec_group_messages(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if (not ctx.caps.group_messages_enabled or not proposal.group_query
            or proposal.start_date is None or proposal.end_date is None):
        return profile_outcome("PermissionDenied"), None
    span = (proposal.start_date.isoformat()
            if proposal.start_date == proposal.end_date
            else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
    ctx.stream.start_step(f"读取群历史消息：{proposal.group_query}（{span}）")
    outcome = read_group_messages(
        ctx.conn, ctx.oauth, ctx.lease, proposal.group_query,
        proposal.start_date, proposal.end_date,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return group_messages_outcome(outcome, ctx.credential_ref), ctx.stream


def _exec_message_search(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    mentions_only = proposal.tool_id == MY_MENTIONS_TOOL
    if not ctx.caps.group_messages_enabled or (not mentions_only and not proposal.message_keyword):
        return profile_outcome("PermissionDenied"), None
    scope_hint = f"群「{proposal.group_query}」" if proposal.group_query else "可见会话"
    if mentions_only:
        ctx.stream.start_step(f"在{scope_hint}查询 @ 你的消息")
    else:
        ctx.stream.start_step(f"在{scope_hint}搜索消息：「{proposal.message_keyword}」")
    outcome = search_messages(
        ctx.conn, ctx.oauth, ctx.lease, None if mentions_only else proposal.message_keyword,
        group_name=proposal.group_query,
        sender_name=None if mentions_only else proposal.message_sender,
        start_date=proposal.start_date,
        end_date=proposal.end_date,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return message_search_outcome(outcome, ctx.credential_ref), ctx.stream


def _exec_unread_chats(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.group_messages_enabled:
        return profile_outcome("PermissionDenied"), None
    step_label = (
        "查询未读会话（排除免打扰）"
        if proposal.unread_exclude_muted
        else "查询未读会话"
    )
    ctx.stream.start_step(step_label)
    outcome = list_unread_chats(
        ctx.conn, ctx.oauth, ctx.lease,
        count=proposal.unread_count,
        exclude_muted=proposal.unread_exclude_muted,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return unread_chats_outcome(outcome, ctx.credential_ref), ctx.stream


def _exec_doc_search(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.doc_search_enabled:
        return profile_outcome("PermissionDenied"), None
    if proposal.doc_folder:
        step_label = "核对文件夹并检索文件" if proposal.doc_query else "列出文件夹内容"
    elif proposal.doc_query:
        step_label = f"搜索可见文档：「{proposal.doc_query}」"
    elif proposal.doc_recent_mode == "edited":
        step_label = "查询最近编辑的文档"
    else:
        step_label = "查询最近访问的文档"
    ctx.stream.start_step(step_label)
    outcome = search_my_docs(
        ctx.conn, ctx.oauth, ctx.lease, proposal.doc_query,
        **({"folder": proposal.doc_folder} if proposal.doc_folder else {}),
        extensions=proposal.doc_extensions or None,
        recent_mode=proposal.doc_recent_mode,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return doc_search_outcome(outcome, ctx.credential_ref, proposal), ctx.stream


def _exec_doc_read(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    if not ctx.caps.doc_search_enabled or not proposal.doc_query:
        return profile_outcome("PermissionDenied"), None
    if proposal.recent_doc_position is not None and not ctx.recent_node_id:
        return profile_outcome("PermissionDenied"), None
    want_summary = (
        bool(proposal.doc_summarize)
        and not proposal.doc_content_keyword
        and bool(getattr(ctx.caps, "doc_summary_enabled", False))
        and ctx.doc_summarizer is not None
    )
    def report_doc_progress(msg: str) -> None:
        ctx.stream.start_step(msg)
        if ctx.doc_progress is not None:
            # Force milestone updates so users see every phase transition cleanly.
            is_milestone = any(tag in msg for tag in ("正在读取", "已读取", "综合生成", "整理并发送"))
            ctx.doc_progress.update(msg, force=is_milestone)

    if proposal.doc_content_keyword:
        ctx.stream.start_step(f"在文档中检索：「{proposal.doc_content_keyword}」")
    elif want_summary:
        label = (
            f"正在定位文档并准备总结（关注点：{proposal.doc_summary_focus}）…"
            if proposal.doc_summary_focus else "正在定位文档并准备总结…"
        )
        report_doc_progress(label)
    else:
        ctx.stream.start_step("读取文档内容")
    outcome = read_my_doc_by_query(
        ctx.conn, ctx.oauth, ctx.lease, proposal.doc_query,
        **({"node_id": ctx.recent_node_id} if ctx.recent_node_id else {}),
        content_keyword=proposal.doc_content_keyword,
        summarize=want_summary,
        summary_focus=proposal.doc_summary_focus if want_summary else None,
        summarizer=ctx.doc_summarizer if want_summary else None,
        on_progress=report_doc_progress if want_summary else None,
        dws_mcp=ctx.dws_mcp, credential_ref=ctx.credential_ref,
    )
    return doc_read_outcome(outcome, ctx.credential_ref), ctx.stream


def _exec_self_profile(ctx: ToolContext, _proposal: ToolProposal) -> ToolExecution:
    ctx.stream.start_step("核验个人授权状态")
    result = read_profile(ctx.conn, ctx.lease, ctx.cipher)
    return profile_outcome(result.check.status, result.credential_ref), ctx.stream


TOOL_EXECUTORS: dict[str, ToolExecutor] = {
    SELF_PROFILE_TOOL: _exec_self_profile,
    CALENDAR_TODAY_TOOL: _exec_calendar_today,
    CALENDAR_RANGE_TOOL: _exec_calendar_range,
    CALENDAR_PROPOSE_TOOL: _exec_calendar_propose,
    CALENDAR_BATCH_CREATE_TOOL: _exec_calendar_batch_create,
    CALENDAR_UPDATE_TOOL: _exec_calendar_modify,
    CALENDAR_CANCEL_TOOL: _exec_calendar_modify,
    TODO_LIST_TOOL: _exec_todo_list,
    TODO_PROPOSE_TOOL: _exec_todo_propose,
    TODO_MANAGE_TOOL: _exec_todo_manage,
    CONTACT_SEARCH_TOOL: _exec_contact_search,
    GROUP_SEARCH_TOOL: _exec_group_search,
    GROUP_DETAIL_TOOL: _exec_group_detail,
    GROUP_MESSAGES_TOOL: _exec_group_messages,
    MESSAGE_SEARCH_TOOL: _exec_message_search,
    MY_MENTIONS_TOOL: _exec_message_search,
    UNREAD_CHATS_TOOL: _exec_unread_chats,
    DOC_SEARCH_TOOL: _exec_doc_search,
    DOC_READ_TOOL: _exec_doc_read,
}


def execute_tool(ctx: ToolContext, proposal: ToolProposal) -> ToolExecution:
    executor = TOOL_EXECUTORS.get(proposal.tool_id)
    if executor is None:
        return profile_outcome("Unsupported"), None
    return detail.observe(detail.for_job(getattr(ctx, "lease", None)), proposal, lambda: executor(ctx, proposal))
