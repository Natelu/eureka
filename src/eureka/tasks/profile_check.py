"""Run the admitted self-profile check and enqueue a private evidence reply."""
from dataclasses import dataclass, field, replace
import logging
import time
from uuid import UUID, uuid4

from eureka.agent.planner import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL,
    CALENDAR_UPDATE_TOOL, CALENDAR_ZONE, TODO_PROPOSE_TOOL, PlanningFailed,
)
from eureka.agent.telemetry import log_fields, task_log_context
from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND, TodoListResult
from eureka.tasks.agent_message_search import execute_message_search, search_message_for_todo
from eureka.tasks.agent_model_steps import DelegationChanged
from eureka.tasks.agent_policy import ExecutionMode, ExecutionPolicy
from eureka.tasks.agent_runtime import AgentContextError, open_agent_context, require_tool_dispatch
from eureka.tasks.message_context import read_message_context, store_message_context
from eureka.tasks.message_todo import (
    checkpoint_message_todo_search, draft_message_todo, message_todo_request, previous_message_position,
)
from eureka.tasks.todo_jobs import bind_agent_todo_request
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID, escape_card_markdown,
)
from eureka.tasks.batch_selection import BatchSelectionSpec, stage_batch_selection
from eureka.tasks.calendar_context import read_calendar_context, refers_to_calendar_query, store_calendar_context
from eureka.tasks.calendar_read_reply import (
    MESSAGE_TODO_NOTICE, TEMPLATE as CALENDAR_READ_REPLY, format_calendar_reply, stage_calendar_notice,
    stage_calendar_reply,
)
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.conditional_todo import execute_conditional_todo
from eureka.tasks.contact_read_reply import format_contact_reply, stage_contact_reply
from eureka.tasks.document_jobs import stage_document_reply
from eureka.tools.document_tools import DOCUMENT_SEARCH_TOOL
from eureka.tasks.group_messages_reply import (
    format_group_messages_reply,
    format_message_search_reply,
    stage_group_messages_reply,
    stage_message_search_reply,
)
from eureka.tasks.group_read_reply import format_group_reply, stage_group_reply
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, profile_subject
from eureka.tasks.todo_read_reply import format_todo_reply, stage_todo_reply
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL,
    CALENDAR_TODAY_TOOL,
    CONTACT_SEARCH_TOOL,
    GROUP_MESSAGES_TOOL,
    GROUP_SEARCH_TOOL,
    MESSAGE_SEARCH_TOOL,
    SELF_PROFILE_TOOL,
    TODO_LIST_TOOL,
    GroupMessagesOutcome,
    MessageSearchOutcome,
    ReadResult,
    build_calendar_batch_create_spec,
    invoke,
    read_calendar_range,
    read_group_messages,
    read_todo_list,
    read_today_calendar,
    resolve_calendar_modification,
    resolve_meeting_proposal,
    search_document_pilot,
    search_org_contacts,
    search_visible_groups,
)
from eureka.tools.calendar_tools import is_meeting_creation_request
from eureka.tools.group_tools import is_group_lookup_request
from eureka.tools.todo_tools import is_todo_status_change_request
from eureka.workplace.entities import Resolution
from eureka.workplace.retrieval import SearchResult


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
class _OfficeNoticeOutcome:
    message: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    ok: bool = True
    template: str = CALENDAR_READ_REPLY


@dataclass(frozen=True)
class _DocumentReadOutcome:
    result: SearchResult = field(repr=False)
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class _TodoReadOutcome:
    result: TodoListResult
    credential_ref: UUID = field(repr=False)
    is_done: bool | None = False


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


def process_profile_check(conn, tenant, installation, cipher):
    return _process(conn, tenant, installation, cipher, command="self_profile")


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher, *,
                        oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None,
                        todo_mcp=None, dws_mcp=None, form_card_enabled=False,
                        ai_card_sender=None, ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
                        ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY, message_search_followup=False, conditional_todo_mode=None, document_pilot=None):
    return _process(conn, tenant, installation, cipher, command="model_query",
                    planner=planner, question_cipher=question_cipher, oauth=oauth,
                    calendar_actor=calendar_actor, calendar_pilot=calendar_pilot, todo_pilot=todo_pilot,
                    todo_mcp=todo_mcp, dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
                    ai_card_sender=ai_card_sender, ai_card_template_id=ai_card_template_id,
                    ai_card_content_key=ai_card_content_key, message_search_followup=message_search_followup,
                    conditional_todo_mode=conditional_todo_mode, document_pilot=document_pilot)


def _handoff_write_proposal(conn, lease, principal, handoff, cipher):
    actor, conversation, kind, command = _require_owner(conn, lease)
    if (kind != "private" or command != "model_query"
            or actor != principal.actor or not actor_admitted(actor, handoff.pilot.actor)):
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
            INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status, trace_id)
            VALUES (%s,%s,%s,%s,'QUEUED',%s)
        """, (lease.tenant, lease.installation, event_key, child_task_id, lease.trace_id or lease.task_id))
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
            request = bind_agent_todo_request(handoff.payload, handoff.credential_ref)
            sealed = handoff.pilot.cipher.seal_todo_request(principal, child_task_id, request)
            conn.execute("""
                INSERT INTO eureka_secrets.todo_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id, sealed))
        with task_log_context(lease):
            logging.getLogger(__name__).info("agent_write_handoff_staged", extra=log_fields(
                "agent_write_handoff_staged", child_task_id=str(child_task_id), command=target_command,
            ))
    conn.execute("UPDATE tasks SET status='SUCCEEDED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                 lease.key)
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    conn.execute("""
        DELETE FROM eureka_secrets.model_questions
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
    return True


def _finish_task_without_outbox(conn, lease, stream, *, status: str, command: str, accepted_read_card: str | None = None) -> None:
    _require_owner(conn, lease)
    if stream is not None and stream.final_delivery_unknown:
        status = "UNKNOWN"
        accepted_read_card = None
    conn.execute("""
        UPDATE tasks SET status=%s, accepted_read_card=%s
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, (status, accepted_read_card, *lease.key))
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    if command == "model_query":
        conn.execute("""
            DELETE FROM eureka_secrets.model_questions
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
        """, lease.key)


def _dispatch_final_card(conn, lease, stream, summary, body, *, failed, before_dispatch=None):
    with conn.transaction():
        _require_owner(conn, lease)
        row = conn.execute("""
            UPDATE tasks SET read_card_dispatched=true
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s) AND NOT read_card_dispatched
            RETURNING task_id
        """, lease.key).fetchone()
        if row is None:
            raise PermissionError("final card dispatch already reserved")
        if before_dispatch is not None:
            before_dispatch()
    return stream.finish_with_result(summary, body, failed=failed)


def _deliver_read_via_ai_card(conn, lease, principal, cipher, result, stream: AICardStreamReporter | None,
                              *, command: str) -> bool:
    """For pure read outcomes with an active AI card, overwrite the card in place after re-checking grant."""
    if stream is None or not stream.started:
        return False

    if isinstance(result, _OfficeNoticeOutcome):
        with conn.transaction():
            current = cipher.credential_is_current(conn, principal, result.credential_ref)
        body = result.message if current else "个人授权已失效，请重新授权后再试。"
        ok = result.ok and current
        if not _dispatch_final_card(conn, lease, stream, "日程与待办", body, failed=not ok):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if ok else "FAILED", command=command)
        return True

    if isinstance(result, _TodoReadOutcome):
        with conn.transaction():
            authorized = (result.result.status in {"ok", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_todo_reply(result.result, authorized=authorized, is_done=result.is_done)
        if authorized:
            summary = "待办查询结果不完整" if result.result.status == "partial" else "已查询待办"
        else:
            summary = "待办查询未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(
                conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command,
                accepted_read_card="todo" if authorized and result.result.status in {"ok", "no_match"} else None,
            )
        return True

    if isinstance(result, _ContactReadOutcome):
        with conn.transaction():
            authorized = (result.result.status in {"resolved", "clarify", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_contact_reply(result.result, authorized=authorized, query_name=result.query_name)
        summary = "已查询通讯录" if authorized else "通讯录查询未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _GroupReadOutcome):
        with conn.transaction():
            authorized = (result.enabled
                          and result.result.status in {"resolved", "clarify", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_group_reply(result.result, authorized=authorized, enabled=result.enabled)
        summary = "已查询群聊" if authorized else "群聊查询未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _GroupMessagesOutcome):
        ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = escape_card_markdown(format_group_messages_reply(result.outcome, authorized=authorized))
        summary = "已读取群历史消息" if authorized else "群历史消息读取未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _MessageSearchOutcome):
        ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = escape_card_markdown(format_message_search_reply(result.outcome, authorized=authorized))
        summary = "已定位相关消息" if authorized else "消息搜索未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            if authorized and not stream.final_delivery_unknown:
                store_message_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      card_accepted=True)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, tuple):
        calendar, credential_ref, date_range = result
        with conn.transaction():
            authorized = (calendar.status in {"ok", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, credential_ref))
        body = format_calendar_reply(calendar, authorized=authorized, date_range=date_range)
        if authorized:
            summary = "日程查询结果不完整" if calendar.status == "partial" else "已查询日程"
        else:
            summary = "日程查询未完成"
        def reserve_calendar_context():
            if command == "model_query" and date_range is not None:
                store_calendar_context(conn, lease, principal, CalendarResult("partial"), credential_ref, cipher, date_range)

        if not _dispatch_final_card(
            conn, lease, stream, summary, body, failed=not authorized, before_dispatch=reserve_calendar_context,
        ):
            return False
        with conn.transaction():
            if command == "model_query" and date_range is not None and not stream.final_delivery_unknown:
                store_calendar_context(conn, lease, principal, calendar, credential_ref, cipher, date_range)
            _finish_task_without_outbox(
                conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command,
                accepted_read_card="calendar" if authorized and calendar.status in {"ok", "no_match"} else None,
            )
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
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not ok)):
            return False
        with conn.transaction():
            conn.execute("""
                INSERT INTO self_profile_checks (tenant_id, installation_id, task_id, result_code)
                VALUES (%s,%s,%s,%s)
            """, (*lease.key, status))
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if ok else "FAILED", command=command)
        return True

    return False


def _process(conn, tenant, installation, cipher, *, command, planner=None, question_cipher=None,
             oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None, todo_mcp=None,
             dws_mcp=None, form_card_enabled=False, ai_card_sender=None,
             ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
             ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY, message_search_followup=False, conditional_todo_mode=None, document_pilot=None):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=command, seconds=120)
        if lease is None:
            return None
        dispatched, = conn.execute("""
            SELECT read_card_dispatched FROM tasks WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, lease.key).fetchone()
        if dispatched:
            _finish_task_without_outbox(conn, lease, None, status="UNKNOWN", command=command)
            return lease.task_id
    try:
        with task_log_context(lease):
            result, stream = _read(
                conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
                calendar_pilot, todo_pilot, todo_mcp, dws_mcp=dws_mcp,
                form_card_enabled=form_card_enabled, ai_card_sender=ai_card_sender,
                ai_card_template_id=ai_card_template_id,
                ai_card_content_key=ai_card_content_key, message_search_followup=message_search_followup,
                conditional_todo_mode=conditional_todo_mode, document_pilot=document_pilot,
            )
        if stream is not None and stream.started:
            with conn.transaction():
                actor = profile_subject(conn, lease)
                principal = Principal(tenant, installation, actor)
            if _deliver_read_via_ai_card(conn, lease, principal, cipher, result, stream, command=command):
                with task_log_context(lease):
                    logging.getLogger(__name__).info("reply_card_finished", extra=log_fields(
                        "reply_card_finished", outcome="UNKNOWN" if stream.final_delivery_unknown else "ACCEPTED",
                    ))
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
            if isinstance(result, _OfficeNoticeOutcome):
                stage_calendar_notice(conn, lease, principal, result.message, result.credential_ref, cipher,
                                      ok=result.ok, template=result.template)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _DocumentReadOutcome):
                stage_document_reply(conn, lease, principal, document_pilot, oauth, result.result, result.credential_ref)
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
                store_message_context(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                stage_message_search_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, tuple):
                calendar, credential_ref, date_range = result
                store_calendar_context(conn, lease, principal, calendar, credential_ref, cipher, date_range)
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
          ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY, message_search_followup=False, conditional_todo_mode=None, document_pilot=None):
    tool = SELF_PROFILE_TOOL
    stream: AICardStreamReporter | None = None
    if planner is not None:
        try:
            execution = open_agent_context(
                conn, lease, cipher, planner, question_cipher, oauth, document_pilot=document_pilot,
            )
        except AgentContextError as exc:
            return ReadResult(ProfileCheck(str(exc))), None
        principal = execution.principal
        actor = principal.actor
        credential_ref = execution.credential_ref
        question, checkpoint = execution.question, execution.checkpoint
        started_at = time.monotonic()
        stream = AICardStreamReporter(
            ai_card_sender, actor, lease.task_id,
            template_id=ai_card_template_id, content_key=ai_card_content_key,
            started_at=started_at,
        )
        try:
            calendar_enabled = oauth is not None and actor_admitted(actor, calendar_actor)
            calendar_write_enabled = (oauth is not None and calendar_pilot is not None
                                      and actor_admitted(actor, calendar_pilot.actor))
            todo_write_enabled = oauth is not None and todo_pilot is not None and actor_admitted(actor, todo_pilot.actor)
            todo_mcp_enabled = oauth is not None and todo_mcp is not None and actor == todo_mcp.actor
            dws_mcp_enabled = oauth is not None and dws_mcp is not None and dws_mcp.allows(principal)
            todo_read_enabled = todo_write_enabled or todo_mcp_enabled or dws_mcp_enabled
            contact_search_enabled = dws_mcp_enabled
            group_search_enabled = dws_mcp_enabled and dws_mcp.allows_group_search(principal)
            group_messages_enabled = dws_mcp_enabled and dws_mcp.allows_group_messages(principal)
            message_todo = message_todo_request(question)
            if message_todo is not None:
                context = None
                position = previous_message_position(question) if not message_todo else None
                if (position is not None and group_messages_enabled
                        and todo_write_enabled and checkpoint is not None):
                    context = read_message_context(conn, lease, execution, cipher, position=position)
                    if context is not None:
                        message_todo = context["arguments"]
                if not message_todo:
                    notice = "请补充群名和消息关键词，例如「把项目群里关于上线检查的消息加到我的待办」。"
                    if position:
                        notice = "未找到该编号对应的群消息。请重新搜索，再用结果中的编号选择。"
                    elif position == 0:
                        notice += " 若上一条搜索列出了多条消息，也可以指定消息编号。"
                    return _OfficeNoticeOutcome(
                        notice,
                        credential_ref, ok=True, template=MESSAGE_TODO_NOTICE,
                    ), None
                if not group_messages_enabled or not todo_write_enabled or checkpoint is None:
                    return _OfficeNoticeOutcome(
                        "从群消息创建个人待办需要群消息查询和待办创建权限。", credential_ref, ok=False,
                        template=MESSAGE_TODO_NOTICE,
                    ), None
                try:
                    proposal = checkpoint_message_todo_search(checkpoint, message_todo)
                    outcome = search_message_for_todo(
                        conn, oauth, lease, execution, proposal, question_cipher, dws_mcp,
                        group_ref=context["group_ref"] if context else None,
                    )
                    if context:
                        selected = tuple(hit for hit in outcome.hits if hit.open_message_id == context["message_id"])
                        outcome = replace(outcome, hits=selected if outcome.group_ref == context["group_ref"] else ())
                    payload = draft_message_todo(outcome)
                except ValueError:
                    payload = None
                if payload is None:
                    return _OfficeNoticeOutcome(
                        "本次未能定位唯一可引用的群消息。请核对群名，或用更具体的关键词重试。",
                        credential_ref, ok=False, template=MESSAGE_TODO_NOTICE,
                    ), None
                return _WriteHandoff("todo", payload, credential_ref, todo_pilot), None
            if not group_search_enabled and is_group_lookup_request(question):
                return _GroupReadOutcome(Resolution("denied"), credential_ref, enabled=False), None
            if is_todo_status_change_request(question):
                return _OfficeNoticeOutcome(
                    "暂时无法通过 Eureka 修改待办完成状态，请在钉钉待办中操作。",
                    credential_ref, ok=False,
                ), None
            meeting_invite_enabled = calendar_write_enabled and dws_mcp_enabled
            if calendar_enabled and not calendar_write_enabled and is_meeting_creation_request(question):
                return _OfficeNoticeOutcome(
                    "你的试点目前只开通了日程查询，暂时不能预约会议。", credential_ref, ok=False,
                ), None
            context = None
            if refers_to_calendar_query(question):
                if not calendar_write_enabled:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                context = read_calendar_context(conn, lease, principal, credential_ref, cipher)
                if context is None:
                    notice = "找不到可引用的上一条日历结果，请先查询日程，或明确要修改的会议日期和名称。"
                    return _OfficeNoticeOutcome(notice, credential_ref, ok=True), None
            policy = ExecutionPolicy(conditional_todo_mode, message_search_followup)
            mode = policy.for_question(question, checkpoint_ready=checkpoint is not None)
            conditional = mode is not ExecutionMode.SINGLE_STEP
            if conditional and (not calendar_enabled or not (dws_mcp_enabled or todo_write_enabled)):
                return _OfficeNoticeOutcome(
                    "当前无法完成下午日程和待办的组合查询，请核对权限或分别查询两项。",
                    credential_ref, ok=False,
                ), None
            document_enabled = (oauth is not None and document_pilot is not None
                                and actor_admitted(actor, document_pilot.actor))
            proposal = planner.plan_tool(
                question, now=execution.received_at, calendar_enabled=calendar_enabled,
                calendar_write_enabled=calendar_write_enabled,
                todo_read_enabled=todo_read_enabled,
                todo_write_enabled=todo_write_enabled,
                contact_search_enabled=contact_search_enabled,
                group_search_enabled=group_search_enabled,
                group_messages_enabled=group_messages_enabled,
                meeting_invite_enabled=meeting_invite_enabled,
                form_card_enabled=form_card_enabled,
                **({"document_search_enabled": True} if document_enabled else {}),
                **({"checkpoint": checkpoint} if checkpoint is not None else {}),
                **({"calendar_context_dates": context["dates"]} if context is not None else {}),
                **({"conditional_calendar": True} if conditional else {}),
            )
            if proposal is None or (context is not None and proposal.tool_id != CALENDAR_UPDATE_TOOL):
                return ReadResult(ProfileCheck("Unsupported")), None
            if mode is ExecutionMode.SINGLE_STEP and proposal.tool_id != MESSAGE_SEARCH_TOOL:
                require_tool_dispatch(conn, lease, execution, cipher)
            if conditional:
                message, ok = execute_conditional_todo(
                    conn, lease, execution, proposal, oauth=oauth, calendar_actor=calendar_actor,
                    todo_actor=todo_pilot.actor if todo_pilot else None,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                    question_cipher=question_cipher, planner=planner,
                    model_followup=mode is ExecutionMode.BOUNDED_LOOP, stream=stream,
                )
                return _OfficeNoticeOutcome(message, credential_ref, ok=ok), stream
            if proposal.tool_id == CALENDAR_TODAY_TOOL:
                if not calendar_enabled:
                    return (CalendarResult("denied"), credential_ref, None), None
                stream.start_step("查询本人主日历（今天）")
                day = execution.received_at.astimezone(CALENDAR_ZONE).date()
                cal_res = read_today_calendar(conn, oauth, lease, pilot_actor=calendar_actor, day=day,
                                              expected_ref=credential_ref)
                return (cal_res, credential_ref, (day, day)), stream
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
                    pilot_actor=calendar_actor, expected_ref=credential_ref,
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
                        expected_ref=credential_ref,
                        form_card_enabled=form_card_enabled,
                    )
                    if kind == "proposal":
                        return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
                    if kind == "batch":
                        return _BatchHandoff(content, credential_ref, calendar_pilot), None
                    return _OfficeNoticeOutcome(content, credential_ref, ok=(kind == "notice")), None
                return _WriteHandoff("calendar", proposal.calendar_request, credential_ref, calendar_pilot), None
            if proposal.tool_id == CALENDAR_BATCH_CREATE_TOOL:
                if not (calendar_write_enabled and form_card_enabled and proposal.calendar_batch_create):
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
                return _BatchHandoff(spec, credential_ref, calendar_pilot), None
            if proposal.tool_id in (CALENDAR_UPDATE_TOOL, CALENDAR_CANCEL_TOOL):
                if not calendar_write_enabled or not proposal.calendar_modify:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                modification = proposal.calendar_modify
                if context is not None:
                    start_day, end_day = context["dates"]
                    modification = {**modification, "target_start_date": start_day, "target_end_date": end_day,
                                    "context_refs": context["refs"], "select_one": True}
                    modification.pop("target_summary", None)
                    modification.pop("target_start_time", None)
                kind, content = resolve_calendar_modification(
                    conn, oauth, lease, modification,
                    pilot_actor=calendar_pilot.actor, form_card_enabled=form_card_enabled, dws_mcp=dws_mcp,
                )
                if kind == "proposal":
                    return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
                if kind == "batch":
                    return _BatchHandoff(content, credential_ref, calendar_pilot), None
                return _OfficeNoticeOutcome(content, credential_ref, ok=(kind == "notice")), None
            if proposal.tool_id == DOCUMENT_SEARCH_TOOL:
                if not document_enabled or not proposal.document_keyword:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                result = search_document_pilot(
                    conn, oauth, principal, proposal.document_keyword, admitted=True,
                    pilot_actor=document_pilot.actor, workspace=document_pilot.workspace,
                    expected_ref=credential_ref,
                )
                return _DocumentReadOutcome(result, credential_ref), None
            if proposal.tool_id == TODO_LIST_TOOL:
                if not todo_read_enabled:
                    return _TodoReadOutcome(TodoListResult("denied"), credential_ref, proposal.todo_is_done), None
                stream.start_step("查询本组织及个人待办")
                todo_res = read_todo_list(
                    conn, oauth, lease, is_done=proposal.todo_is_done,
                    pilot_actor=todo_pilot.actor if todo_pilot else None,
                    todo_mcp=todo_mcp if todo_mcp_enabled else None,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                    expected_ref=credential_ref,
                )
                return _TodoReadOutcome(todo_res, credential_ref, proposal.todo_is_done), stream
            if proposal.tool_id == TODO_PROPOSE_TOOL:
                if not todo_write_enabled or not proposal.todo_subject:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                return _WriteHandoff("todo", proposal.todo_subject, credential_ref, todo_pilot), None
            if proposal.tool_id == CONTACT_SEARCH_TOOL:
                query_name = proposal.contact_query or ""
                if not contact_search_enabled or not query_name:
                    return _ContactReadOutcome(ContactSearchResult(Resolution("denied")), credential_ref, query_name), None
                stream.start_step(f"查询本组织通讯录：{query_name}")
                contact_res = search_org_contacts(
                    conn, oauth, lease, query_name,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                    expected_ref=credential_ref,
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
                stream.start_step(escape_card_markdown(f"读取群历史消息：{proposal.group_query}（{span}）"))
                outcome = read_group_messages(
                    conn, oauth, lease, proposal.group_query,
                    proposal.start_date, proposal.end_date,
                    dws_mcp=dws_mcp, credential_ref=credential_ref,
                )
                return _GroupMessagesOutcome(outcome, credential_ref), stream
            if proposal.tool_id == MESSAGE_SEARCH_TOOL:
                if not group_messages_enabled or not proposal.message_keyword:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                outcome = execute_message_search(
                    conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                    cipher=cipher, question_cipher=question_cipher, planner=planner, policy=policy, stream=stream,
                )
                return _MessageSearchOutcome(outcome, credential_ref), stream
            tool = proposal.tool_id
            stream.start_step("核验个人授权状态")
        except DelegationChanged:
            return ReadResult(ProfileCheck("CredentialRevoked")), stream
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
            DELETE FROM eureka_secrets.message_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.calendar_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))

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
