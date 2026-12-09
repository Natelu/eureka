"""Run the admitted self-profile check and enqueue a private evidence reply."""
from dataclasses import dataclass, field
import logging
import time
from uuid import UUID, uuid4

from eureka.agent.harness import AgentLoopHarness
from eureka.agent.loop_tools import LoopToolContext, LoopToolRegistry
from eureka.agent.planner import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL,
    CALENDAR_UPDATE_TOOL, TODO_MANAGE_TOOL, TODO_PROPOSE_TOOL, PlanningFailed,
)
from eureka.agent.policy import AgentLoopSettings
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND, TodoListResult
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID,
)
from eureka.tasks.batch_selection import BatchSelectionSpec, stage_batch_selection
from eureka.tasks.calendar_read_reply import (
    format_calendar_reply, stage_calendar_notice, stage_calendar_reply,
)
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.contact_read_reply import format_contact_reply, stage_contact_reply, stage_lookup_reply
from eureka.tasks.doc_read_reply import (
    format_doc_read_reply,
    format_doc_search_reply,
    stage_doc_read_reply,
    stage_doc_search_reply,
)
from eureka.tasks.group_messages_reply import (
    format_group_messages_reply,
    format_message_search_reply,
    format_unread_chats_reply,
    stage_group_messages_reply,
    stage_message_search_reply,
    stage_unread_chats_reply,
)
from eureka.tasks.group_read_reply import TEMPLATE as GROUP_READ_TEMPLATE, format_group_reply, stage_group_reply
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, profile_subject
from eureka.tasks.todo_read_reply import format_todo_reply, stage_todo_notice, stage_todo_reply
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL,
    CALENDAR_TODAY_TOOL,
    CONTACT_SEARCH_TOOL,
    DOC_READ_TOOL,
    DOC_SEARCH_TOOL,
    GROUP_MESSAGES_TOOL,
    GROUP_SEARCH_TOOL,
    MESSAGE_SEARCH_TOOL,
    MY_MENTIONS_TOOL,
    SELF_PROFILE_TOOL,
    TODO_LIST_TOOL,
    UNREAD_CHATS_TOOL,
    DocReadOutcome,
    DocSearchOutcome,
    GroupMessagesOutcome,
    MessageSearchOutcome,
    ReadResult,
    UnreadChatsOutcome,
    build_calendar_batch_create_spec,
    build_todo_batch_create_spec,
    invoke,
    list_unread_chats,
    read_calendar_range,
    read_group_messages,
    read_my_doc_by_query,
    read_todo_list,
    read_today_calendar,
    resolve_active_delegated_token,
    resolve_calendar_modification,
    resolve_meeting_proposal,
    resolve_todo_modification,
    search_messages,
    search_my_docs,
    search_org_contacts,
    search_visible_groups,
)
from eureka.tools.group_tools import is_group_lookup_request
from eureka.workplace.entities import Resolution


@dataclass(frozen=True)
class _WriteHandoff:
    kind: str
    payload: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    pilot: object = field(repr=False)


@dataclass(frozen=True)
class _BatchHandoff:
    spec: BatchSelectionSpec = field(repr=False)
    credential_ref: UUID = field(repr=False)
    pilot: object = field(repr=False)


@dataclass(frozen=True)
class _CalendarNoticeOutcome:
    message: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    ok: bool = True


@dataclass(frozen=True)
class _TodoReadOutcome:
    result: TodoListResult
    credential_ref: UUID = field(repr=False)
    is_done: bool | None = False


@dataclass(frozen=True)
class _TodoNoticeOutcome:
    message: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    ok: bool = True


@dataclass(frozen=True)
class _ContactReadOutcome:
    result: ContactSearchResult
    credential_ref: UUID = field(repr=False)
    query_name: str = field(repr=False)


@dataclass(frozen=True)
class _GroupReadOutcome:
    result: Resolution = field(repr=False)
    credential_ref: UUID = field(repr=False)
    enabled: bool = True


@dataclass(frozen=True)
class _GroupMessagesOutcome:
    outcome: GroupMessagesOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class _MessageSearchOutcome:
    outcome: MessageSearchOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class _UnreadChatsOutcome:
    outcome: UnreadChatsOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class _DocSearchOutcome:
    outcome: DocSearchOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class _DocReadOutcome:
    outcome: DocReadOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class _AgentLoopOutcome:
    answer: str = field(repr=False)
    summary_label: str
    credential_ref: UUID = field(repr=False)


def _resolve_write_proposal(
    conn,
    oauth,
    lease,
    credential_ref,
    proposal,
    *,
    calendar_write_enabled: bool,
    meeting_invite_enabled: bool,
    form_card_enabled: bool,
    todo_write_enabled: bool,
    calendar_pilot,
    todo_pilot,
    dws_mcp,
):
    """Turn a validated write ToolProposal into a terminal confirmation handoff (never executes writes)."""
    if proposal.tool_id == CALENDAR_PROPOSE_TOOL:
        if not calendar_write_enabled or not proposal.calendar_request:
            return None
        if proposal.calendar_attendee_names:
            if not meeting_invite_enabled:
                return None
            kind, content = resolve_meeting_proposal(
                conn, oauth, lease, proposal.calendar_request, proposal.calendar_attendee_names,
                pilot_actor=calendar_pilot.actor, dws_mcp=dws_mcp,
                form_card_enabled=form_card_enabled,
            )
            if kind == "proposal":
                return _WriteHandoff("calendar", content, credential_ref, calendar_pilot)
            if kind == "batch":
                return _BatchHandoff(content, credential_ref, calendar_pilot)
            return _CalendarNoticeOutcome(content, credential_ref, ok=(kind == "notice"))
        return _WriteHandoff("calendar", proposal.calendar_request, credential_ref, calendar_pilot)
    if proposal.tool_id == CALENDAR_BATCH_CREATE_TOOL:
        if not (calendar_write_enabled and form_card_enabled and proposal.calendar_batch_create):
            return None
        spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
        return _BatchHandoff(spec, credential_ref, calendar_pilot)
    if proposal.tool_id in (CALENDAR_UPDATE_TOOL, CALENDAR_CANCEL_TOOL):
        if not calendar_write_enabled or not proposal.calendar_modify:
            return None
        kind, content = resolve_calendar_modification(
            conn, oauth, lease, proposal.calendar_modify,
            pilot_actor=calendar_pilot.actor, form_card_enabled=form_card_enabled, dws_mcp=dws_mcp,
        )
        if kind == "proposal":
            return _WriteHandoff("calendar", content, credential_ref, calendar_pilot)
        if kind == "batch":
            return _BatchHandoff(content, credential_ref, calendar_pilot)
        return _CalendarNoticeOutcome(content, credential_ref, ok=(kind == "notice"))
    if proposal.tool_id == TODO_PROPOSE_TOOL:
        if not todo_write_enabled:
            return None
        if proposal.todo_batch_create:
            if not form_card_enabled:
                return None
            spec = build_todo_batch_create_spec(proposal.todo_batch_create)
            return _BatchHandoff(spec, credential_ref, todo_pilot)
        if not proposal.todo_subject:
            return None
        return _WriteHandoff("todo", proposal.todo_subject, credential_ref, todo_pilot)
    if proposal.tool_id == TODO_MANAGE_TOOL:
        if not (todo_write_enabled and dws_mcp is not None and proposal.todo_manage):
            return None
        kind, content = resolve_todo_modification(
            conn, oauth, lease, proposal.todo_manage,
            pilot_actor=todo_pilot.actor, dws_mcp=dws_mcp,
            form_card_enabled=form_card_enabled,
        )
        if kind == "proposal":
            return _WriteHandoff("todo", content, credential_ref, todo_pilot)
        if kind == "batch":
            return _BatchHandoff(content, credential_ref, todo_pilot)
        return _TodoNoticeOutcome(content, credential_ref, ok=(kind == "notice"))
    return None


def process_profile_check(conn, tenant, installation, cipher):
    return _process(conn, tenant, installation, cipher, command="self_profile")


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher, *,
                        oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None,
                        todo_mcp=None, dws_mcp=None, form_card_enabled=False,
                        ai_card_sender=None, ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
                        ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY,
                        agent_loop: AgentLoopSettings | None = None,
                        loop_harness: AgentLoopHarness | None = None):
    return _process(conn, tenant, installation, cipher, command="model_query",
                    planner=planner, question_cipher=question_cipher, oauth=oauth,
                    calendar_actor=calendar_actor, calendar_pilot=calendar_pilot, todo_pilot=todo_pilot,
                    todo_mcp=todo_mcp, dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
                    ai_card_sender=ai_card_sender, ai_card_template_id=ai_card_template_id,
                    ai_card_content_key=ai_card_content_key,
                    agent_loop=agent_loop, loop_harness=loop_harness)


def _handoff_write_proposal(conn, lease, principal, handoff, cipher):
    actor, conversation, kind, command = _require_owner(conn, lease)
    if (kind != "private" or command != "model_query"
            or actor != principal.actor or actor != handoff.pilot.actor):
        raise PermissionError("write proposal handoff requires the admitted private requester")
    if not cipher.credential_is_current(conn, principal, handoff.credential_ref):
        return False
    target_command = CALENDAR_COMMAND if handoff.kind == "calendar" else TODO_COMMAND
    event_key = f"model-{handoff.kind}:{lease.task_id}"
    inserted = conn.execute("""
        INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                 conversation_kind, command)
        VALUES (%s,%s,%s,%s,%s,'private',%s)
        ON CONFLICT DO NOTHING RETURNING event_key
    """, (lease.tenant, lease.installation, event_key, actor, conversation, target_command)).fetchone()
    if inserted is not None:
        child_task_id = uuid4()
        conn.execute("""
            INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status)
            VALUES (%s,%s,%s,%s,'QUEUED')
        """, (lease.tenant, lease.installation, event_key, child_task_id))
        conn.execute("""
            INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)
        """, (lease.tenant, lease.installation, child_task_id))
        if handoff.kind == "calendar":
            sealed = handoff.pilot.cipher.seal_calendar_request(principal, child_task_id, handoff.payload)
            conn.execute("""
                INSERT INTO eureka_secrets.calendar_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id, sealed))
        else:
            sealed = handoff.pilot.cipher.seal_todo_request(principal, child_task_id, handoff.payload)
            conn.execute("""
                INSERT INTO eureka_secrets.todo_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id, sealed))
    conn.execute("UPDATE tasks SET status='SUCCEEDED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                 lease.key)
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    conn.execute("""
        DELETE FROM eureka_secrets.model_questions
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
    return True


def _finish_task_without_outbox(conn, lease, *, status: str, command: str) -> None:
    _require_owner(conn, lease)
    conn.execute("UPDATE tasks SET status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                 (status, *lease.key))
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    if command == "model_query":
        conn.execute("""
            DELETE FROM eureka_secrets.model_questions
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, lease.key)


def _deliver_read_via_ai_card(conn, lease, principal, cipher, result, stream: AICardStreamReporter | None,
                              *, command: str) -> bool:
    """For pure read outcomes with an active AI card, overwrite the card in place after re-checking grant."""
    if stream is None or not stream.started:
        return False

    if isinstance(result, _TodoReadOutcome):
        with conn.transaction():
            authorized = (result.result.status in {"ok", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_todo_reply(result.result, authorized=authorized, is_done=result.is_done)
        summary = "已查询待办" if authorized else "待办查询未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _ContactReadOutcome):
        with conn.transaction():
            authorized = (result.result.status in {"resolved", "clarify", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_contact_reply(result.result, authorized=authorized, query_name=result.query_name)
        summary = "已查询通讯录" if authorized else "通讯录查询未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _GroupReadOutcome):
        with conn.transaction():
            authorized = (result.enabled
                          and result.result.status in {"resolved", "clarify", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_group_reply(result.result, authorized=authorized, enabled=result.enabled)
        summary = "已查询群聊" if authorized else "群聊查询未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _GroupMessagesOutcome):
        ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_group_messages_reply(result.outcome, authorized=authorized)
        summary = "已读取群历史消息" if authorized else "群历史消息读取未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _MessageSearchOutcome):
        ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_message_search_reply(result.outcome, authorized=authorized)
        if result.outcome.keyword is None:
            summary = "已查询 @ 你的消息" if authorized else "未完成 @ 提及查询"
        else:
            summary = "已定位相关消息" if authorized else "消息搜索未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _UnreadChatsOutcome):
        with conn.transaction():
            authorized = (result.outcome.status in {"ok", "no_match"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_unread_chats_reply(result.outcome, authorized=authorized)
        summary = "已查询未读会话" if authorized else "未读会话查询未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _DocSearchOutcome):
        with conn.transaction():
            authorized = (result.outcome.status in {"ok", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_doc_search_reply(result.outcome, authorized=authorized)
        summary = "已搜索文档" if authorized else "文档搜索未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _AgentLoopOutcome):
        with conn.transaction():
            authorized = cipher.credential_is_current(conn, principal, result.credential_ref)
        body = result.answer if authorized else PROFILE_REPLIES["profile_denied_v1"]
        summary = result.summary_label if authorized else "个人授权已失效"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _DocReadOutcome):
        ok_statuses = {"ok", "clarify", "no_match", "unsupported_type", "file_too_large", "empty_text", "not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_doc_read_reply(result.outcome, authorized=authorized)
        if not authorized:
            summary = "文档读取未完成"
        elif result.outcome.status == "ok":
            summary = "已在文档中完成检索" if result.outcome.content_keyword else "已读取文档内容"
        elif result.outcome.status == "no_match":
            summary = "未找到匹配文档"
        else:
            summary = "已定位文档"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, tuple):
        calendar, credential_ref, date_range = result
        with conn.transaction():
            authorized = (calendar.status in {"ok", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, credential_ref))
        body = format_calendar_reply(calendar, authorized=authorized, date_range=date_range)
        summary = "已查询日程" if authorized else "日程查询未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, ReadResult):
        status = result.check.status
        with conn.transaction():
            if status == "OK" and not cipher.credential_is_current(conn, principal, result.credential_ref):
                status = "CredentialRevoked"
        if status == "OK":
            body, summary, ok = PROFILE_REPLIES["profile_ok_v1"], "已核验个人授权", True
        elif status in {"PermissionDenied", "CredentialRevoked"}:
            body, summary, ok = PROFILE_REPLIES["profile_denied_v1"], "个人授权核验未通过", False
        else:
            body, summary, ok = PROFILE_REPLIES["profile_unavailable_v1"], "个人授权核验暂不可用", False
        if not stream.finish_with_result(summary, body, failed=(not ok)):
            return False
        with conn.transaction():
            conn.execute("""
                INSERT INTO self_profile_checks (tenant_id, installation_id, task_id, result_code)
                VALUES (%s,%s,%s,%s)
            """, (*lease.key, status))
            _finish_task_without_outbox(conn, lease, status="SUCCEEDED" if ok else "FAILED", command=command)
        return True

    return False


def _process(conn, tenant, installation, cipher, *, command, planner=None, question_cipher=None,
             oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None, todo_mcp=None,
             dws_mcp=None, form_card_enabled=False, ai_card_sender=None,
             ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
             ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY,
             agent_loop: AgentLoopSettings | None = None,
             loop_harness: AgentLoopHarness | None = None):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=command, seconds=120)
    if lease is None:
        return None
    try:
        result, stream = _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
                               calendar_pilot, todo_pilot, todo_mcp, dws_mcp=dws_mcp,
                               form_card_enabled=form_card_enabled, ai_card_sender=ai_card_sender,
                               ai_card_template_id=ai_card_template_id,
                               ai_card_content_key=ai_card_content_key,
                               agent_loop=agent_loop, loop_harness=loop_harness)
        if stream is not None and stream.started:
            with conn.transaction():
                actor = profile_subject(conn, lease)
                principal = Principal(tenant, installation, actor)
            if _deliver_read_via_ai_card(conn, lease, principal, cipher, result, stream, command=command):
                return lease.task_id
        with conn.transaction():
            actor = profile_subject(conn, lease)
            principal = Principal(tenant, installation, actor)
            if isinstance(result, _WriteHandoff):
                if _handoff_write_proposal(conn, lease, principal, result, cipher):
                    return lease.task_id
                result = ReadResult(ProfileCheck("CredentialRevoked"))
            if isinstance(result, _BatchHandoff):
                if stage_batch_selection(conn, lease, principal, result.credential_ref,
                                         result.spec, result.pilot.cipher):
                    return lease.task_id
                result = ReadResult(ProfileCheck("CredentialRevoked"))
            if isinstance(result, _CalendarNoticeOutcome):
                stage_calendar_notice(conn, lease, principal, result.message, result.credential_ref, cipher,
                                      ok=result.ok)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _TodoReadOutcome):
                stage_todo_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                 is_done=result.is_done)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _TodoNoticeOutcome):
                stage_todo_notice(conn, lease, principal, result.message, result.credential_ref, cipher,
                                  ok=result.ok)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _ContactReadOutcome):
                stage_contact_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                    query_name=result.query_name)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _GroupReadOutcome):
                stage_group_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                  enabled=result.enabled)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _GroupMessagesOutcome):
                stage_group_messages_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _MessageSearchOutcome):
                stage_message_search_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _UnreadChatsOutcome):
                stage_unread_chats_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _DocSearchOutcome):
                stage_doc_search_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _AgentLoopOutcome):
                authorized = cipher.credential_is_current(conn, principal, result.credential_ref)
                message = result.answer if authorized else PROFILE_REPLIES["profile_denied_v1"]
                stage_lookup_reply(
                    conn, lease, principal, message,
                    result.credential_ref if authorized else None,
                    cipher, template=GROUP_READ_TEMPLATE,
                )
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _DocReadOutcome):
                stage_doc_read_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, tuple):
                calendar, credential_ref, date_range = result
                stage_calendar_reply(conn, lease, principal, calendar, credential_ref, cipher,
                                     date_range=date_range)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            status = result.check.status
            if status == "OK" and not cipher.credential_is_current(conn, principal, result.credential_ref):
                status = "CredentialRevoked"
            conn.execute("""
                INSERT INTO self_profile_checks (tenant_id, installation_id, task_id, result_code)
                VALUES (%s,%s,%s,%s)
            """, (*lease.key, status))
            if command == "model_query":
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
            if status == "OK":
                finish_with_reply(conn, lease, template="profile_ok_v1")
            elif status in {"PermissionDenied", "CredentialRevoked"}:
                finish_with_reply(conn, lease, template="profile_denied_v1", status="FAILED")
            elif command == "model_query" and status == "Unsupported":
                finish_with_reply(conn, lease, template="help_v1", status="FAILED")
            else:
                finish_with_reply(conn, lease, template="profile_unavailable_v1", status="FAILED")
    except PermissionError:
        # A replacement worker or disabled installation owns the next transition.
        return None
    return lease.task_id


def _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
          calendar_pilot=None, todo_pilot=None, todo_mcp=None, *, dws_mcp=None,
          form_card_enabled=False, ai_card_sender=None,
          ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
          ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY,
          agent_loop: AgentLoopSettings | None = None,
          loop_harness: AgentLoopHarness | None = None):
    tool = SELF_PROFILE_TOOL
    stream: AICardStreamReporter | None = None
    if planner is not None:
        with conn.transaction():
            actor = profile_subject(conn, lease)
            principal = Principal(lease.tenant, lease.installation, actor)
        if oauth is not None:
            try:
                credential_ref, _ = resolve_active_delegated_token(conn, oauth, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked")), None
            except AuthorizationUnavailable:
                return ReadResult(ProfileCheck("Transient")), None
        else:
            try:
                credential_ref, _ = cipher.active_credential(conn, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked")), None
        with conn.transaction():
            try:
                question = question_cipher.take_question(conn, principal, lease.task_id)
            except PermissionError:
                return ReadResult(ProfileCheck("InvalidArgument")), None
        if question is None:
            return ReadResult(ProfileCheck("InvalidArgument")), None
        started_at = time.monotonic()
        stream = AICardStreamReporter(
            ai_card_sender, actor, lease.task_id,
            template_id=ai_card_template_id, content_key=ai_card_content_key,
            started_at=started_at,
        )
        try:
            calendar_enabled = oauth is not None and actor == calendar_actor
            calendar_write_enabled = (oauth is not None and calendar_pilot is not None
                                      and actor == calendar_pilot.actor)
            todo_write_enabled = oauth is not None and todo_pilot is not None and actor == todo_pilot.actor
            todo_mcp_enabled = oauth is not None and todo_mcp is not None and actor == todo_mcp.actor
            dws_mcp_enabled = oauth is not None and dws_mcp is not None and dws_mcp.allows(principal)
            todo_read_enabled = todo_write_enabled or todo_mcp_enabled or dws_mcp_enabled
            contact_search_enabled = dws_mcp_enabled
            group_search_enabled = dws_mcp_enabled and dws_mcp.allows_group_search(principal)
            group_messages_enabled = dws_mcp_enabled and dws_mcp.allows_group_messages(principal)
            doc_search_enabled = dws_mcp_enabled and dws_mcp.allows_doc_search(principal)
            if not group_search_enabled and is_group_lookup_request(question):
                return _GroupReadOutcome(Resolution("denied"), credential_ref, enabled=False), None
            todo_manage_enabled = todo_write_enabled and dws_mcp_enabled
            meeting_invite_enabled = calendar_write_enabled and dws_mcp_enabled
            if agent_loop is not None and loop_harness is not None and agent_loop.allows(principal):
                def _grant_current() -> bool:
                    with conn.transaction():
                        return cipher.credential_is_current(conn, principal, credential_ref)

                ctx = LoopToolContext(
                    conn=conn,
                    oauth=oauth,
                    lease=lease,
                    credential_ref=credential_ref,
                    grant_is_current=_grant_current,
                    resolve_write=lambda prop: _resolve_write_proposal(
                        conn, oauth, lease, credential_ref, prop,
                        calendar_write_enabled=calendar_write_enabled,
                        meeting_invite_enabled=meeting_invite_enabled,
                        form_card_enabled=form_card_enabled,
                        todo_write_enabled=todo_write_enabled,
                        calendar_pilot=calendar_pilot,
                        todo_pilot=todo_pilot,
                        dws_mcp=dws_mcp,
                    ),
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                    calendar_actor=calendar_actor,
                    todo_pilot=todo_pilot,
                    todo_mcp=todo_mcp if todo_mcp_enabled else None,
                    calendar_enabled=calendar_enabled,
                    calendar_write_enabled=calendar_write_enabled,
                    meeting_invite_enabled=meeting_invite_enabled,
                    form_card_enabled=form_card_enabled,
                    todo_read_enabled=todo_read_enabled,
                    todo_write_enabled=todo_write_enabled,
                    todo_manage_enabled=todo_manage_enabled,
                    contact_search_enabled=contact_search_enabled,
                    group_search_enabled=group_search_enabled,
                    group_messages_enabled=group_messages_enabled,
                    doc_search_enabled=doc_search_enabled,
                )
                loop_res = loop_harness.run(
                    question,
                    LoopToolRegistry(ctx),
                    grant_is_current=_grant_current,
                    on_step=stream.start_step,
                )
                logging.getLogger(__name__).info(
                    "agent_loop finished kind=%s audit=%s", loop_res.kind, loop_res.audit,
                )
                if loop_res.kind == "handoff" and loop_res.terminal is not None:
                    if stream.started:
                        stream.finish_with_result("已生成确认草稿", "请在下方的确认卡片中核对并确认操作。")
                    return loop_res.terminal, None
                if loop_res.kind == "revoked":
                    return ReadResult(ProfileCheck("CredentialRevoked")), stream
                if loop_res.kind == "answer":
                    return _AgentLoopOutcome(loop_res.answer, loop_res.summary_label, credential_ref), stream
                return ReadResult(ProfileCheck("Transient")), stream
            proposal = planner.plan_tool(
                question, calendar_enabled=calendar_enabled,
                calendar_write_enabled=calendar_write_enabled,
                todo_read_enabled=todo_read_enabled,
                todo_write_enabled=todo_write_enabled,
                todo_manage_enabled=todo_manage_enabled,
                contact_search_enabled=contact_search_enabled,
                group_search_enabled=group_search_enabled,
                group_messages_enabled=group_messages_enabled,
                doc_search_enabled=doc_search_enabled,
                meeting_invite_enabled=meeting_invite_enabled,
                form_card_enabled=form_card_enabled,
            )
            if proposal is None:
                return ReadResult(ProfileCheck("Unsupported")), None
            if proposal.tool_id == CALENDAR_TODAY_TOOL:
                if not calendar_enabled:
                    return (CalendarResult("denied"), credential_ref, None), None
                stream.start_step("查询本人主日历（今天）")
                cal_res = read_today_calendar(conn, oauth, lease, pilot_actor=calendar_actor)
                return (cal_res, credential_ref, None), stream
            if proposal.tool_id == CALENDAR_RANGE_TOOL:
                date_range = (proposal.start_date, proposal.end_date)
                if not calendar_enabled:
                    return (CalendarResult("denied"), credential_ref, date_range), None
                span = (proposal.start_date.isoformat()
                        if proposal.start_date == proposal.end_date
                        else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
                stream.start_step(f"查询本人主日历（{span}）")
                cal_res = read_calendar_range(
                    conn, oauth, lease, proposal.start_date, proposal.end_date,
                    pilot_actor=calendar_actor,
                )
                return (cal_res, credential_ref, date_range), stream
            # Write flows go directly to FormCard / StandardCard without an extra top AI progress card.
            if proposal.tool_id == CALENDAR_PROPOSE_TOOL:
                if not calendar_write_enabled or not proposal.calendar_request:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                if proposal.calendar_attendee_names:
                    if not meeting_invite_enabled:
                        return ReadResult(ProfileCheck("PermissionDenied")), None
                    kind, content = resolve_meeting_proposal(
                        conn, oauth, lease, proposal.calendar_request, proposal.calendar_attendee_names,
                        pilot_actor=calendar_pilot.actor, dws_mcp=dws_mcp,
                        form_card_enabled=form_card_enabled,
                    )
                    if kind == "proposal":
                        return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
                    if kind == "batch":
                        return _BatchHandoff(content, credential_ref, calendar_pilot), None
                    return _CalendarNoticeOutcome(content, credential_ref, ok=(kind == "notice")), None
                return _WriteHandoff("calendar", proposal.calendar_request, credential_ref, calendar_pilot), None
            if proposal.tool_id == CALENDAR_BATCH_CREATE_TOOL:
                if not (calendar_write_enabled and form_card_enabled and proposal.calendar_batch_create):
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
                return _BatchHandoff(spec, credential_ref, calendar_pilot), None
            if proposal.tool_id in (CALENDAR_UPDATE_TOOL, CALENDAR_CANCEL_TOOL):
                if not calendar_write_enabled or not proposal.calendar_modify:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                kind, content = resolve_calendar_modification(
                    conn, oauth, lease, proposal.calendar_modify,
                    pilot_actor=calendar_pilot.actor, form_card_enabled=form_card_enabled, dws_mcp=dws_mcp,
                )
                if kind == "proposal":
                    return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
                if kind == "batch":
                    return _BatchHandoff(content, credential_ref, calendar_pilot), None
                return _CalendarNoticeOutcome(content, credential_ref, ok=(kind == "notice")), None
            if proposal.tool_id == TODO_LIST_TOOL:
                if not todo_read_enabled:
                    return _TodoReadOutcome(TodoListResult("denied"), credential_ref, proposal.todo_is_done), None
                stream.start_step("查询本组织及个人待办")
                todo_res = read_todo_list(
                    conn, oauth, lease, is_done=proposal.todo_is_done,
                    pilot_actor=todo_pilot.actor if todo_pilot else None,
                    todo_mcp=todo_mcp if todo_mcp_enabled else None,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                )
                return _TodoReadOutcome(todo_res, credential_ref, proposal.todo_is_done), stream
            if proposal.tool_id == TODO_PROPOSE_TOOL:
                if not todo_write_enabled:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                if proposal.todo_batch_create:
                    if not form_card_enabled:
                        return ReadResult(ProfileCheck("PermissionDenied")), None
                    spec = build_todo_batch_create_spec(proposal.todo_batch_create)
                    return _BatchHandoff(spec, credential_ref, todo_pilot), None
                if not proposal.todo_subject:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                return _WriteHandoff("todo", proposal.todo_subject, credential_ref, todo_pilot), None
            if proposal.tool_id == TODO_MANAGE_TOOL:
                if not todo_manage_enabled or not proposal.todo_manage:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                kind, content = resolve_todo_modification(
                    conn, oauth, lease, proposal.todo_manage,
                    pilot_actor=todo_pilot.actor, dws_mcp=dws_mcp,
                    form_card_enabled=form_card_enabled,
                )
                if kind == "proposal":
                    return _WriteHandoff("todo", content, credential_ref, todo_pilot), None
                if kind == "batch":
                    return _BatchHandoff(content, credential_ref, todo_pilot), None
                return _TodoNoticeOutcome(content, credential_ref, ok=(kind == "notice")), None
            if proposal.tool_id == CONTACT_SEARCH_TOOL:
                query_name = proposal.contact_query or ""
                if not contact_search_enabled or not query_name:
                    return _ContactReadOutcome(ContactSearchResult(Resolution("denied")), credential_ref, query_name), None
                stream.start_step(f"查询本组织通讯录：{query_name}")
                contact_res = search_org_contacts(
                    conn, oauth, lease, query_name,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                )
                return _ContactReadOutcome(contact_res, credential_ref, query_name), stream
            if proposal.tool_id == GROUP_SEARCH_TOOL:
                if not group_search_enabled or not proposal.group_query:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                stream.start_step("查询本组织内部群")
                groups = search_visible_groups(conn, oauth, lease, proposal.group_query,
                                               dws_mcp=dws_mcp, credential_ref=credential_ref)
                return _GroupReadOutcome(groups, credential_ref), stream
            if proposal.tool_id == GROUP_MESSAGES_TOOL:
                if (not group_messages_enabled or not proposal.group_query
                        or proposal.start_date is None or proposal.end_date is None):
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                span = (proposal.start_date.isoformat()
                        if proposal.start_date == proposal.end_date
                        else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
                stream.start_step(f"读取群历史消息：{proposal.group_query}（{span}）")
                outcome = read_group_messages(
                    conn, oauth, lease, proposal.group_query,
                    proposal.start_date, proposal.end_date,
                    dws_mcp=dws_mcp, credential_ref=credential_ref,
                )
                return _GroupMessagesOutcome(outcome, credential_ref), stream
            if proposal.tool_id in (MESSAGE_SEARCH_TOOL, MY_MENTIONS_TOOL):
                mentions_only = proposal.tool_id == MY_MENTIONS_TOOL
                if not group_messages_enabled or (not mentions_only and not proposal.message_keyword):
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                scope_hint = f"群「{proposal.group_query}」" if proposal.group_query else "可见会话"
                if mentions_only:
                    stream.start_step(f"在{scope_hint}查询 @ 你的消息")
                else:
                    stream.start_step(f"在{scope_hint}搜索消息：「{proposal.message_keyword}」")
                outcome = search_messages(
                    conn, oauth, lease, None if mentions_only else proposal.message_keyword,
                    group_name=proposal.group_query,
                    sender_name=None if mentions_only else proposal.message_sender,
                    start_date=proposal.start_date,
                    end_date=proposal.end_date,
                    dws_mcp=dws_mcp, credential_ref=credential_ref,
                )
                return _MessageSearchOutcome(outcome, credential_ref), stream
            if proposal.tool_id == UNREAD_CHATS_TOOL:
                if not group_messages_enabled:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                step_label = (
                    "查询未读会话（排除免打扰）"
                    if proposal.unread_exclude_muted
                    else "查询未读会话"
                )
                stream.start_step(step_label)
                outcome = list_unread_chats(
                    conn, oauth, lease,
                    count=proposal.unread_count,
                    exclude_muted=proposal.unread_exclude_muted,
                    dws_mcp=dws_mcp, credential_ref=credential_ref,
                )
                return _UnreadChatsOutcome(outcome, credential_ref), stream
            if proposal.tool_id == DOC_SEARCH_TOOL:
                if not doc_search_enabled:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                if proposal.doc_query:
                    step_label = f"搜索可见文档：「{proposal.doc_query}」"
                elif proposal.doc_recent_mode == "edited":
                    step_label = "查询最近编辑的文档"
                else:
                    step_label = "查询最近访问的文档"
                stream.start_step(step_label)
                outcome = search_my_docs(
                    conn, oauth, lease, proposal.doc_query,
                    extensions=proposal.doc_extensions or None,
                    recent_mode=proposal.doc_recent_mode,
                    dws_mcp=dws_mcp, credential_ref=credential_ref,
                )
                return _DocSearchOutcome(outcome, credential_ref), stream
            if proposal.tool_id == DOC_READ_TOOL:
                if not doc_search_enabled or not proposal.doc_query:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                if proposal.doc_content_keyword:
                    stream.start_step(f"在文档中检索：「{proposal.doc_content_keyword}」")
                else:
                    stream.start_step("读取文档内容")
                outcome = read_my_doc_by_query(
                    conn, oauth, lease, proposal.doc_query,
                    content_keyword=proposal.doc_content_keyword,
                    dws_mcp=dws_mcp, credential_ref=credential_ref,
                )
                return _DocReadOutcome(outcome, credential_ref), stream
            tool = proposal.tool_id
            stream.start_step("核验个人授权状态")
        except PlanningFailed:
            return ReadResult(ProfileCheck("Transient")), None
        profile_res = invoke(conn, lease, tool, {}, version=1,
                             admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
        return profile_res, stream
    return invoke(conn, lease, tool, {}, version=1,
                  admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher), None


def discard_expired_questions(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.model_questions
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.calendar_read_replies
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.todo_read_replies
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.contact_read_replies
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
