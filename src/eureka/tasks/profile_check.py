"""Run the admitted self-profile check and enqueue a private evidence reply."""
from dataclasses import dataclass, field, replace
import logging
from uuid import UUID, uuid4

from eureka.agent.planner import (
    CALENDAR_UPDATE_TOOL, TODO_PROPOSE_TOOL, PlanningFailed,
)
from eureka.agent.telemetry import log_fields, task_log_context
from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND
from eureka.tasks.agent_calendar import CALENDAR_READ_TOOL_IDS, CALENDAR_TOOL_IDS, CalendarReadOutcome, execute_calendar_tool
from eureka.tasks.agent_directory import DIRECTORY_TOOL_IDS, ContactReadOutcome, GroupReadOutcome, execute_directory_tool
from eureka.agent.skills import requested_search_source
from eureka.tasks.agent_outcomes import BatchHandoff, OfficeNoticeOutcome, WriteHandoff
from eureka.tasks.agent_message_search import (
    execute_exact_group_search, execute_message_search, observe_scoped_message_search,
)
from eureka.tasks.agent_model_steps import DelegationChanged, take_followup
from eureka.tasks.agent_policy import ExecutionMode, ExecutionPolicy
from eureka.tasks.agent_runtime import AgentContextError, checkpoint_fixed_tool, open_agent_context, require_tool_dispatch
from eureka.tasks.agent_todo import TodoReadOutcome, execute_todo_read
from eureka.tasks.conversation import continue_read, summarize
from eureka.tasks.conversation_store import discard_expired_turns, remember
from eureka.tasks.office_queries import office_query
from eureka.tasks.request_cancellation import CheckpointPaused, expire_paused_requests
from eureka.tasks.message_context import read_message_context, store_history_context, store_message_context
from eureka.tasks.meeting_clarification import (
    CLOCK_PROMPT as MEETING_CLOCK_PROMPT, DATE_PROMPT as MEETING_DATE_PROMPT, PROMPT as MEETING_TIME_PROMPT, PendingMeeting,
    discard_expired_meeting_clarifications, meeting_clock_reply, meeting_time_reply, missing_meeting_time,
    read_meeting_clarification, resolve_meeting_time, apply_time_fields,
    store_meeting_clarification,
)
from eureka.tasks.message_todo import (
    draft_history_todo, draft_message_todo, message_todo_request, previous_message_position,
    todo_candidate_position, todo_message_candidates,
)
from eureka.tasks.todo_jobs import bind_agent_todo_request
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID, escape_card_markdown,
)
from eureka.tasks.batch_selection import stage_batch_selection, pending_selections
from eureka.tools.gateway_meeting import edit_selection
from eureka.tools.calendar_tools import EDIT_DRAFT
from eureka.tasks.conversation_store import latest_delivered_turn
from eureka.tasks.calendar_context import read_calendar_context, refers_to_calendar_query, store_calendar_context
from eureka.tasks.calendar_read_reply import (
    MESSAGE_TODO_NOTICE, format_calendar_reply, stage_calendar_notice,
    stage_calendar_reply,
)
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND, bind_calendar_request
from eureka.tasks.conditional_todo import execute_conditional_todo
from eureka.tasks.contact_read_reply import format_contact_reply, stage_contact_reply
from eureka.tasks.document_content import (
    DocumentReadOutcome, candidate_notice, draft_document_todo, execute_document_request, search_document_for_agent,
)
from eureka.tasks.document_directory_read import execute_document_directory_read
from eureka.tasks.document_jobs import parse_document_todo_reference, stage_document_reply
from eureka.tools.document_tools import DOCUMENT_SEARCH_TOOL
from eureka.tools.group_tools import MESSAGE_SEARCH
from eureka.tasks.group_document_read import execute_group_document_read
from eureka.tasks.group_history_summary import (
    GroupHistoryOutcome, classify_group_history, execute_group_history, explicit_group_search, group_history_request, read_group_history,
)
from eureka.tasks.group_messages_reply import (
    format_group_messages_reply,
    group_card_summary,
    format_message_search_reply,
    stage_group_messages_reply,
    stage_message_search_reply,
)
from eureka.tasks.group_read_reply import format_group_reply, stage_group_reply
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, profile_subject
from eureka.tasks.todo_read_reply import format_todo_reply, stage_todo_reply, todo_result_is_authorized
from eureka.tasks.write_progress import read_write_progress, write_progress_commands
from eureka.tools.gateway import (
    GROUP_MESSAGES_TOOL,
    MESSAGE_SEARCH_TOOL,
    SELF_PROFILE_TOOL,
    TODO_LIST_TOOL,
    GroupMessagesOutcome,
    MessageSearchOutcome,
    ReadResult,
    invoke,
)
from eureka.tools.calendar_tools import is_meeting_creation_request
from eureka.tools.group_tools import is_group_lookup_request
from eureka.tools.todo_tools import FILTERED_TODOS, filtered_todo_request, is_todo_status_change_request
from eureka.workplace.entities import Resolution
from eureka.workplace.retrieval import SearchResult


@dataclass(frozen=True)
class _MessageSearchOutcome:
    outcome: MessageSearchOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)
    todo_selection: bool = False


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
            request = bind_calendar_request(handoff.payload, handoff.credential_ref)
            sealed = handoff.pilot.cipher.seal_calendar_request(principal, child_task_id, request)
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


def _reserve_final_card(conn, lease):
    _require_owner(conn, lease)
    row = conn.execute("""
        UPDATE tasks SET read_card_dispatched=true
        WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s) AND NOT read_card_dispatched
        RETURNING task_id
    """, lease.key).fetchone()
    if row is None:
        raise PermissionError("final card dispatch already reserved")


def _dispatch_final_card(conn, lease, stream, summary, body, *, failed, before_dispatch=None):
    with conn.transaction():
        _reserve_final_card(conn, lease)
        if before_dispatch is not None:
            before_dispatch()
    return stream.finish_with_result(summary, body, failed=failed)


def _reserve_progress_step(conn, lease, *, first):
    with conn.transaction():
        _require_owner(conn, lease)
        if first:
            conn.execute("""
                UPDATE tasks SET ai_progress_reserved=true
                WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
            """, lease.key)


def _deliver_read_via_ai_card(conn, lease, principal, cipher, result, stream: AICardStreamReporter | None,
                              *, command: str) -> bool:
    """For pure read outcomes with an active AI card, overwrite the card in place after re-checking grant."""
    if stream is None or not stream.started:
        return False

    if isinstance(result, OfficeNoticeOutcome):
        with conn.transaction():
            current = cipher.credential_is_current(conn, principal, result.credential_ref)
        body = result.message if current else "个人授权已失效，请重新授权后再试。"
        ok = result.ok and current
        if not _dispatch_final_card(conn, lease, stream, "日程与待办", body, failed=not ok):
            return False
        with conn.transaction():
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if ok else "FAILED", command=command)
        return True

    if isinstance(result, TodoReadOutcome):
        with conn.transaction():
            _reserve_final_card(conn, lease)
            authorized = todo_result_is_authorized(conn, principal, result.result, result.credential_ref, cipher)
        body = escape_card_markdown(format_todo_reply(result.result, authorized=authorized, is_done=result.is_done,
                                                     filter_label=result.filter_label))
        if authorized:
            summary = "待办查询结果不完整" if result.result.status == "partial" else "已查询待办"
        else:
            summary = "待办查询未完成"
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            if authorized and not stream.final_delivery_unknown:
                remember(conn, lease, principal, result.credential_ref, cipher, summarize(result), card=True)
            _finish_task_without_outbox(
                conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command,
                accepted_read_card="todo" if authorized and result.result.status in {"ok", "no_match"} else None,
            )
        return True

    if isinstance(result, ContactReadOutcome):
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

    if isinstance(result, GroupReadOutcome):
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

    if isinstance(result, GroupHistoryOutcome):
        ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = escape_card_markdown(format_group_messages_reply(
            result.outcome, authorized=authorized, summarize=result.summarize,
        ))
        if authorized:
            summary = group_card_summary(
                result.outcome.status, bool(result.outcome.messages),
                "已整理群讨论要点" if result.summarize else "已读取群历史消息",
            )
        else:
            summary = "群讨论整理未完成" if result.summarize else "群历史消息读取未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            if authorized and not stream.final_delivery_unknown:
                store_history_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      card_accepted=True, summarize=result.summarize)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, _MessageSearchOutcome):
        ok_statuses = {"ok", "no_match", "partial", "clarify_group", "group_partial", "group_not_found"}
        with conn.transaction():
            authorized = (result.outcome.status in ok_statuses
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = escape_card_markdown(format_message_search_reply(
            result.outcome, authorized=authorized, todo_selection=result.todo_selection,
        ))
        summary = group_card_summary(
            result.outcome.status, bool(result.outcome.hits),
            "请选择要转为待办的消息" if result.todo_selection else "已定位相关消息",
        )
        if not authorized:
            summary = "消息搜索未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            if authorized and not stream.final_delivery_unknown:
                store_message_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      card_accepted=True, todo_selection=result.todo_selection)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, CalendarReadOutcome):
        calendar, credential_ref, date_range = result.result, result.credential_ref, result.date_range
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
                pending = CalendarResult("partial", video_only=calendar.video_only)
                store_calendar_context(conn, lease, principal, pending, credential_ref, cipher, date_range)

        if not _dispatch_final_card(
            conn, lease, stream, summary, body, failed=not authorized, before_dispatch=reserve_calendar_context,
        ):
            return False
        with conn.transaction():
            if command == "model_query" and date_range is not None and not stream.final_delivery_unknown:
                store_calendar_context(conn, lease, principal, calendar, credential_ref, cipher, date_range)
                if authorized:
                    remember(conn, lease, principal, credential_ref, cipher, summarize(result), card=True)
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
        dispatched, checkpoint_paused, previous_progress = conn.execute("""
            SELECT read_card_dispatched, checkpoint_paused, ai_progress_reserved
            FROM tasks WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, lease.key).fetchone()
        if dispatched:
            _finish_task_without_outbox(conn, lease, None, status="UNKNOWN", command=command)
            return lease.task_id
    progress = AICardStreamReporter(
        None if checkpoint_paused and previous_progress else ai_card_sender, lease.actor, lease.task_id,
        template_id=ai_card_template_id, content_key=ai_card_content_key,
        before_step=lambda *, first: _reserve_progress_step(conn, lease, first=first),
    )
    try:
        with task_log_context(lease):
            result, stream = _read(
                conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
                calendar_pilot, todo_pilot, todo_mcp, dws_mcp=dws_mcp,
                form_card_enabled=form_card_enabled, stream=progress, message_search_followup=message_search_followup,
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
            turn = summarize(result)
            if command == "model_query" and turn is not None:
                remember(conn, lease, principal, result.credential_ref, cipher, turn)
            if isinstance(result, WriteHandoff):
                if _handoff_write_proposal(conn, lease, principal, result, cipher):
                    return lease.task_id
                result = ReadResult(ProfileCheck("CredentialRevoked"))
            if isinstance(result, BatchHandoff):
                if stage_batch_selection(conn, lease, principal, result.credential_ref,
                                         result.spec, result.pilot.cipher, replaces=result.replaces):
                    return lease.task_id
                result = (OfficeNoticeOutcome("原选择卡已失效或已提交，请核对最新状态。", result.credential_ref, ok=False)
                          if result.replaces else ReadResult(ProfileCheck("CredentialRevoked")))
            if isinstance(result, OfficeNoticeOutcome):
                if result.pending_meeting is not None:
                    store_meeting_clarification(conn, lease, principal, result.credential_ref, cipher,
                                                result.pending_meeting)
                stage_calendar_notice(conn, lease, principal, result.message, result.credential_ref, cipher,
                                      ok=result.ok, template=result.template)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, DocumentReadOutcome):
                stage_document_reply(conn, lease, principal, document_pilot, oauth, result.result, result.credential_ref,
                                     notice=result.notice, preview=result.preview, group_evidence=result.group_evidence,
                                     directory_evidence=result.directory_evidence)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, TodoReadOutcome):
                stage_todo_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                 is_done=result.is_done, filter_label=result.filter_label)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, ContactReadOutcome):
                stage_contact_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                    query_name=result.query_name)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, GroupReadOutcome):
                stage_group_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                  enabled=result.enabled)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, GroupHistoryOutcome):
                store_history_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      summarize=result.summarize)
                stage_group_messages_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                           summarize=result.summarize)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, _MessageSearchOutcome):
                store_message_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      todo_selection=result.todo_selection)
                stage_message_search_reply(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                           todo_selection=result.todo_selection)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, CalendarReadOutcome):
                calendar, credential_ref, date_range = result.result, result.credential_ref, result.date_range
                if date_range is not None:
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
    except CheckpointPaused:
        progress.pause()
        with task_log_context(lease):
            logging.getLogger(__name__).info("agent_paused", extra=log_fields("agent_paused", outcome="PAUSED"))
        return lease.task_id
    except PermissionError:
        with conn.transaction():
            cancelled = conn.execute("""
                SELECT 1 FROM tasks WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s) AND status='CANCELLED'
            """, lease.key).fetchone()
        if cancelled is not None:
            progress.cancel()
        # A replacement worker or disabled installation owns the next transition.
        return None
    return lease.task_id


def _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
          calendar_pilot=None, todo_pilot=None, todo_mcp=None, *, dws_mcp=None,
          form_card_enabled=False, stream=None, message_search_followup=False, conditional_todo_mode=None, document_pilot=None):
    tool = SELF_PROFILE_TOOL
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
        pending_meeting = None
        meeting_times = None
        try:
            status_commands = write_progress_commands(question)
            if status_commands:
                return read_write_progress(conn, lease, execution, status_commands, cipher), None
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
            document_enabled = (oauth is not None and document_pilot is not None
                                and actor_admitted(actor, document_pilot.actor))
            source = requested_search_source(question)
            if source == "news":
                return OfficeNoticeOutcome("我目前无法检索实时公开新闻。", credential_ref), None
            if source == "documents" and not document_enabled:
                return OfficeNoticeOutcome("当前无法检索你的试点知识库。需要我查聊天里分享过的文档链接吗？",
                                          credential_ref), None
            document_position = parse_document_todo_reference(question)
            if document_position is not None:
                return draft_document_todo(
                    conn, lease, execution, position=document_position, oauth=oauth, cipher=cipher,
                    document_pilot=document_pilot if document_enabled else None,
                    todo_pilot=todo_pilot if todo_write_enabled else None,
                ), None
            try:
                document_result = execute_document_request(
                    conn, lease, execution, oauth=oauth, pilot=document_pilot if document_enabled else None,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None, question_cipher=question_cipher,
                )
            except ValueError:
                document_result = DocumentReadOutcome(SearchResult("unavailable"), credential_ref, "content_unavailable")
            if document_result is not None:
                if not document_enabled:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                return document_result, None
            if checkpoint is not None:
                scoped = office_query(conn, lease, execution, oauth=oauth, cipher=cipher, question_cipher=question_cipher,
                                      dws_mcp=dws_mcp, group_enabled=group_messages_enabled, calendar_actor=calendar_actor,
                                      calendar_enabled=calendar_enabled, stream=stream)
                if scoped is not None:
                    return scoped
            history = None
            if checkpoint is not None:
                try:
                    history = group_history_request(question, execution.received_at)
                except ValueError:
                    return GroupHistoryOutcome(GroupMessagesOutcome("invalid_period"), credential_ref), None
            if history is not None:
                if not group_messages_enabled:
                    return GroupHistoryOutcome(GroupMessagesOutcome("denied"), credential_ref), None
                stream.start_step("读取指定日期的群历史消息")
                outcome = execute_group_history(
                    conn, lease, execution, history.arguments, oauth=oauth, dws_mcp=dws_mcp,
                    question_cipher=question_cipher,
                )
                if history.sender and outcome.status in {"ok", "no_match", "partial"}:
                    matches = tuple(item for item in outcome.messages if item.title == history.sender)
                    status = outcome.status if matches or outcome.status == "partial" else "no_match"
                    outcome = replace(outcome, status=status, messages=matches, sender_filter=history.sender)
                if history.summarize and dws_mcp.group_summary_model_enabled:
                    try:
                        outcome = classify_group_history(conn, lease, execution, outcome, planner=planner,
                                                         question_cipher=question_cipher)
                    except DelegationChanged:
                        return GroupHistoryOutcome(GroupMessagesOutcome("denied"), credential_ref), stream
                return GroupHistoryOutcome(outcome, credential_ref, summarize=history.summarize), stream
            if checkpoint is not None:
                try:
                    search = explicit_group_search(question, execution.received_at)
                    if search:
                        proposal = MESSAGE_SEARCH.parse_arguments(search)
                except ValueError:
                    return OfficeNoticeOutcome("请核对群名、关键词和消息日期范围。", credential_ref, ok=False), None
                if search:
                    if not group_messages_enabled:
                        return _MessageSearchOutcome(MessageSearchOutcome("denied"), credential_ref), None
                    outcome = execute_exact_group_search(
                        conn, lease, execution, proposal, search, oauth=oauth, dws_mcp=dws_mcp,
                        question_cipher=question_cipher, planner=planner, stream=stream,
                    )
                    return _MessageSearchOutcome(outcome, credential_ref), stream
            message_todo = message_todo_request(question)
            choice = todo_candidate_position(question)
            position = choice if choice is not None else previous_message_position(question)
            if message_todo is not None or position is not None:
                context = None
                if (position is not None and group_messages_enabled
                        and todo_write_enabled and checkpoint is not None):
                    context = read_message_context(
                        conn, lease, execution, cipher, position=position, require_todo_selection=choice is not None,
                    )
                    if context is not None:
                        message_todo = context["arguments"]
                if not message_todo:
                    notice = "请补充群名和消息关键词，例如「把项目群里关于上线检查的消息加到我的待办」。"
                    if position:
                        notice = "未找到该编号对应的群消息。请重新搜索，再用结果中的编号选择。"
                    elif position == 0:
                        notice += " 若上一条搜索列出了多条消息，也可以指定消息编号。"
                    return OfficeNoticeOutcome(
                        notice,
                        credential_ref, ok=True, template=MESSAGE_TODO_NOTICE,
                    ), None
                if not group_messages_enabled or not todo_write_enabled or checkpoint is None:
                    return OfficeNoticeOutcome(
                        "从群消息创建个人待办需要群消息查询和待办创建权限。", credential_ref, ok=False,
                        template=MESSAGE_TODO_NOTICE,
                    ), None
                try:
                    if context and context.get("from_history"):
                        outcome = execute_group_history(
                            conn, lease, execution, message_todo, oauth=oauth, dws_mcp=dws_mcp,
                            question_cipher=question_cipher, expected_group_ref=context["group_ref"],
                        )
                        payload = draft_history_todo(outcome, group_ref=context["group_ref"],
                                                     message_id=context["message_id"])
                    else:
                        proposal = checkpoint_fixed_tool(checkpoint, MESSAGE_SEARCH, message_todo)
                        outcome = observe_scoped_message_search(
                            conn, oauth, lease, execution, proposal, question_cipher, dws_mcp,
                            group_ref=context["group_ref"] if context else None,
                        )
                        if context:
                            selected = tuple(hit for hit in outcome.hits if hit.open_message_id == context["message_id"])
                            outcome = replace(outcome, hits=selected if outcome.group_ref == context["group_ref"] else ())
                        elif (candidates := todo_message_candidates(outcome)) is not None:
                            stream.start_step("整理可转为待办的群消息")
                            return _MessageSearchOutcome(candidates, credential_ref, todo_selection=True), stream
                        payload = draft_message_todo(outcome)
                except ValueError:
                    payload = None
                if payload is None:
                    return OfficeNoticeOutcome(
                        "本次未能定位唯一可引用的群消息。请核对群名，或用更具体的关键词重试。",
                        credential_ref, ok=False, template=MESSAGE_TODO_NOTICE,
                    ), None
                return WriteHandoff("todo", payload, credential_ref, todo_pilot), None
            if not group_search_enabled and is_group_lookup_request(question):
                return GroupReadOutcome(Resolution("denied"), credential_ref, enabled=False), None
            if is_todo_status_change_request(question):
                return OfficeNoticeOutcome(
                    "暂时无法通过 Eureka 修改待办完成状态，请在钉钉待办中操作。",
                    credential_ref, ok=False,
                ), None
            meeting_invite_enabled = calendar_write_enabled and dws_mcp_enabled
            if calendar_enabled and not calendar_write_enabled and is_meeting_creation_request(question):
                return OfficeNoticeOutcome(
                    "你的试点目前只开通了日程查询，暂时不能预约会议。", credential_ref, ok=False,
                ), None
            context = None
            if refers_to_calendar_query(question):
                if not calendar_write_enabled:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                context = read_calendar_context(conn, lease, principal, credential_ref, cipher)
                if context is None:
                    notice = "找不到可引用的上一条日历结果，请先查询日程，或明确要修改的会议日期和名称。"
                    return OfficeNoticeOutcome(notice, credential_ref, ok=True), None
            policy = ExecutionPolicy(conditional_todo_mode, message_search_followup)
            mode = policy.for_question(question, checkpoint_ready=checkpoint is not None)
            conditional = mode is not ExecutionMode.SINGLE_STEP
            if conditional and (not calendar_enabled or not (dws_mcp_enabled or todo_write_enabled)):
                return OfficeNoticeOutcome(
                    "当前无法完成下午日程和待办的组合查询，请核对权限或分别查询两项。",
                    credential_ref, ok=False,
                ), None
            draft = prior = incomplete = time_reply = None
            selections = ()
            if (meeting_invite_enabled and form_card_enabled and checkpoint and
                    not (conditional or context or source)):
                selections = pending_selections(conn, lease, execution, calendar_pilot.cipher)
                if len(selections) == 1:
                    draft = selections[0]
            if calendar_write_enabled and checkpoint is not None:
                time_reply = meeting_time_reply(question)
                if missing_meeting_time(question):
                    return OfficeNoticeOutcome(
                        MEETING_TIME_PROMPT, credential_ref,
                        pending_meeting=PendingMeeting(question, execution.received_at),
                    ), None
                if time_reply is not None:
                    pending_meeting = read_meeting_clarification(conn, lease, execution, cipher)
                    if len(selections) > 1:
                        return OfficeNoticeOutcome("有多个待选会议，请先在相应卡片取消不再需要的草稿。", credential_ref), None
                    if pending_meeting is None and not draft and meeting_clock_reply(time_reply):
                        return OfficeNoticeOutcome(
                            "找不到可继续的会议请求。请告诉我会议主题和要安排的时间。", credential_ref,
                        ), None
                    if pending_meeting is not None and draft:
                        return OfficeNoticeOutcome("有多个会议请求，请说明要修改哪一场。", credential_ref), None
                    if pending_meeting is not None:
                        try:
                            resolved = resolve_meeting_time(time_reply, pending_meeting, execution.received_at)
                        except ValueError:
                            return OfficeNoticeOutcome(
                                "请补充明确且还没过去的日期和时间，例如「明天下午 2 点」。",
                                credential_ref, pending_meeting=pending_meeting,
                            ), None
                        if isinstance(resolved, PendingMeeting):
                            prompt = MEETING_TIME_PROMPT
                            if resolved.clock is not None:
                                prompt = MEETING_DATE_PROMPT
                            elif resolved.day is not None:
                                prompt = MEETING_CLOCK_PROMPT
                            return OfficeNoticeOutcome(prompt, credential_ref, pending_meeting=resolved), None
                        meeting_times = resolved
                        question = pending_meeting.question
            if checkpoint is not None and meeting_times is None:
                continuation = continue_read(
                    conn, lease, execution, cipher=cipher, question_cipher=question_cipher, oauth=oauth, stream=stream,
                    calendar_actor=calendar_actor if calendar_enabled else None, todo_enabled=todo_read_enabled,
                    todo_actor=todo_pilot.actor if todo_pilot else None,
                    todo_mcp=todo_mcp if todo_mcp_enabled else None, dws_mcp=dws_mcp if dws_mcp_enabled else None,
                )
                if continuation is not None:
                    return continuation
            filters = filtered_todo_request(question) if checkpoint and not conditional and meeting_times is None else None
            if checkpoint and not (filters or conditional or context or meeting_times or source):
                if calendar_write_enabled and not time_reply:
                    incomplete = read_meeting_clarification(conn, lease, execution, cipher)
                if calendar_enabled or todo_read_enabled:
                    prior = latest_delivered_turn(conn, lease, execution, cipher)
                    if prior and not (todo_read_enabled if prior["topic"] == "todo" else calendar_enabled):
                        prior = None
            if filters:
                if not todo_read_enabled:
                    return OfficeNoticeOutcome("当前无法查询本人待办。", credential_ref, ok=False), None
                proposal = checkpoint_fixed_tool(checkpoint, FILTERED_TODOS, filters)
            else:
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
                    **({"draft_version": ",".join(str(v) for v, _ in selections)} if selections and not incomplete else {}),
                    **({"time_prompt": True, "draft_version": incomplete.received_at.isoformat()} if incomplete else {}),
                    **({"prior_read": prior} if prior else {}),
                    **({"document_search_enabled": True} if document_enabled else {}),
                    **({"checkpoint": checkpoint} if checkpoint is not None else {}),
                    **({"calendar_context_dates": context["dates"]} if context is not None else {}),
                    **({"conditional_calendar": True} if conditional else {}),
                    **({"meeting_times": meeting_times} if meeting_times is not None else {}),
                )
            if len(selections) > 1 and (proposal is None or proposal.tool_id == EDIT_DRAFT.tool_id):
                return OfficeNoticeOutcome("有多个待选会议，请先在相应卡片取消不再需要的草稿。", credential_ref), None
            if incomplete and (proposal is None or proposal.tool_id == EDIT_DRAFT.tool_id):
                changes = proposal.calendar_modify if proposal else {}
                if not changes or proposal.calendar_attendee_names or "shift_minutes" in changes or draft:
                    return OfficeNoticeOutcome("请明确要继续的会议和开始日期、时间。", credential_ref,
                                               pending_meeting=incomplete), None
                pending_meeting = incomplete
                try:
                    resolved = apply_time_fields(incomplete, changes, execution.received_at)
                except (ValueError, OverflowError):
                    return OfficeNoticeOutcome("请补充有效且未过去的会议时间。", credential_ref,
                                               pending_meeting=incomplete), None
                if isinstance(resolved, PendingMeeting):
                    prompt = MEETING_DATE_PROMPT if resolved.clock else MEETING_CLOCK_PROMPT
                    return OfficeNoticeOutcome(prompt, credential_ref, pending_meeting=resolved), None
                follow = take_followup(conn, lease, principal, question_cipher, credential_ref,
                                       observation_key=resolved[0].isoformat())
                if follow is None:
                    raise PlanningFailed("missing time continuation")
                proposal = planner.plan_tool(incomplete.question, now=execution.received_at,
                                             calendar_write_enabled=True, meeting_invite_enabled=meeting_invite_enabled,
                                             meeting_times=resolved, checkpoint=follow)
            if draft and proposal is None:
                return OfficeNoticeOutcome("有一场会议正在选人。请说明要追加的姓名、调整的时间或在卡片上选择。", credential_ref), None
            if proposal and proposal.tool_id == EDIT_DRAFT.tool_id:
                if not draft or any(name not in question for name in proposal.calendar_attendee_names):
                    return OfficeNoticeOutcome("请明确要追加的姓名或修改的时间。", credential_ref), None
                require_tool_dispatch(conn, lease, execution, cipher)
                kind, content = edit_selection(conn, oauth, lease, execution, draft[1], proposal, calendar_pilot.actor, dws_mcp)
                if kind == "batch":
                    return BatchHandoff(content, credential_ref, calendar_pilot, draft[0]), None
                return OfficeNoticeOutcome(content, credential_ref, ok=kind == "notice"), None
            if proposal is None and pending_meeting is not None:
                raise PlanningFailed("meeting draft was not produced")
            if proposal is None or (context is not None and proposal.tool_id != CALENDAR_UPDATE_TOOL):
                return ReadResult(ProfileCheck("Unsupported")), None
            checkpointed_read = checkpoint is not None and proposal.tool_id in (
                CALENDAR_READ_TOOL_IDS | DIRECTORY_TOOL_IDS | {TODO_LIST_TOOL, DOCUMENT_SEARCH_TOOL, GROUP_MESSAGES_TOOL}
            )
            if mode is ExecutionMode.SINGLE_STEP and proposal.tool_id != MESSAGE_SEARCH_TOOL and not checkpointed_read:
                require_tool_dispatch(conn, lease, execution, cipher)
            if conditional:
                message, ok = execute_conditional_todo(
                    conn, lease, execution, proposal, oauth=oauth, calendar_actor=calendar_actor,
                    todo_actor=todo_pilot.actor if todo_pilot else None,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                    question_cipher=question_cipher, planner=planner,
                    model_followup=mode is ExecutionMode.BOUNDED_LOOP, stream=stream,
                )
                return OfficeNoticeOutcome(message, credential_ref, ok=ok), stream
            if proposal.tool_id in CALENDAR_TOOL_IDS:
                return execute_calendar_tool(
                    conn, lease, execution, proposal, oauth=oauth, reader=calendar_actor if calendar_enabled else None,
                    pilot=calendar_pilot if calendar_write_enabled else None, meeting_invites=meeting_invite_enabled,
                    form_card_enabled=form_card_enabled, dws_mcp=dws_mcp, context=context, stream=stream,
                    question_cipher=question_cipher,
                )
            if proposal.tool_id == DOCUMENT_SEARCH_TOOL:
                if not document_enabled or not proposal.document_keyword:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                if (dws_mcp_enabled and dws_mcp.composed_read_enabled and dws_mcp.document_url
                        and dws_mcp.evidence_comparison_enabled
                        and checkpoint is not None and message_search_followup == "loop"):
                    return execute_document_directory_read(
                        conn, lease, execution, proposal, oauth=oauth, pilot=document_pilot,
                        dws_mcp=dws_mcp, cipher=question_cipher, planner=planner,
                    ), None
                result = search_document_for_agent(
                    conn, lease, execution, proposal.document_keyword, oauth=oauth, pilot=document_pilot,
                    question_cipher=question_cipher,
                )
                notice = candidate_notice(result, dws_mcp if dws_mcp_enabled else None, checkpoint)
                return DocumentReadOutcome(result, credential_ref, notice), None
            if proposal.tool_id == TODO_LIST_TOOL:
                return execute_todo_read(
                    conn, lease, execution, proposal, oauth=oauth, pilot_actor=todo_pilot.actor if todo_pilot else None,
                    todo_mcp=todo_mcp if todo_mcp_enabled else None, dws_mcp=dws_mcp if dws_mcp_enabled else None,
                    enabled=todo_read_enabled, stream=stream, question_cipher=question_cipher,
                )
            if proposal.tool_id == TODO_PROPOSE_TOOL:
                if not todo_write_enabled or not proposal.todo_subject:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                return WriteHandoff("todo", proposal.todo_subject, credential_ref, todo_pilot), None
            if proposal.tool_id in DIRECTORY_TOOL_IDS:
                return execute_directory_tool(
                    conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                    contact_enabled=contact_search_enabled, group_enabled=group_search_enabled,
                    stream=stream, question_cipher=question_cipher,
                )
            if proposal.tool_id == GROUP_MESSAGES_TOOL:
                if (not group_messages_enabled or not proposal.group_query
                        or proposal.start_date is None or proposal.end_date is None):
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                span = (proposal.start_date.isoformat()
                        if proposal.start_date == proposal.end_date
                        else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
                stream.start_step(escape_card_markdown(f"读取群历史消息：{proposal.group_query}（{span}）"))
                outcome = read_group_history(
                    conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp, question_cipher=question_cipher,
                )
                return GroupHistoryOutcome(outcome, credential_ref), stream
            if proposal.tool_id == MESSAGE_SEARCH_TOOL:
                if not group_messages_enabled or not proposal.message_keyword:
                    return ReadResult(ProfileCheck("PermissionDenied")), None
                if (dws_mcp.composed_read_enabled and document_enabled and dws_mcp.document_url
                        and proposal.group_query and execution.checkpoint is not None
                        and policy.for_message_search(checkpoint_ready=True, group_scoped=True)
                        is ExecutionMode.BOUNDED_LOOP):
                    outcome = execute_group_document_read(
                        conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                        pilot=document_pilot, cipher=question_cipher, planner=planner,
                    )
                    if isinstance(outcome, DocumentReadOutcome):
                        return outcome, None
                    return _MessageSearchOutcome(outcome, credential_ref), stream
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
            if pending_meeting is not None:
                return OfficeNoticeOutcome(
                    "这次未能生成会议草稿。你可以再发一次开始时间。",
                    credential_ref, ok=False, pending_meeting=pending_meeting,
                ), None
            return ReadResult(ProfileCheck("Transient")), None
        profile_res = invoke(conn, lease, tool, {}, version=1,
                             admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
        return profile_res, stream
    return invoke(conn, lease, tool, {}, version=1,
                  admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher), None


def discard_expired_questions(conn, tenant, installation):
    with conn.transaction():
        expire_paused_requests(conn, tenant, installation)
        discard_expired_turns(conn, tenant, installation)
        conn.execute("""
            DELETE FROM eureka_secrets.message_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.calendar_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        discard_expired_meeting_clarifications(conn, tenant, installation)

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
