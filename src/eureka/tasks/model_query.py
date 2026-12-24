"""Run an admitted model query and hand off verified replies and write proposals."""
from dataclasses import dataclass, field, replace
from functools import partial
import logging
import json
import os
import re
import time
from uuid import UUID, uuid4

from eureka.agent.planner import (
    CALENDAR_PROPOSE_TOOL, CALENDAR_ZONE, TODO_PROPOSE_TOOL, PastMeetingTimeError, PlanningFailed,
    ChatPlanner, ModelCallFailed, InvalidToolProposal,
)
from eureka.agent.budget import MAX_UNIFIED_LOOP_STEPS
from eureka.agent.session import ReadTurn
from eureka.agent.conversation import ConversationContext
from eureka.agent.goal_policy import goal_conflict
from eureka.agent.loop_memory import LoopMemory
from eureka.agent.turn import contact_detail_refs
from eureka.tools.context_tools import COMMANDS, PROGRESS
from eureka.tools.proposals import ToolProposal
from eureka.tools.calendar_tools import CALENDAR_UPDATE_TOOL
from eureka.tools.participant_selection import (
    ParticipantClarification, repeats_participant_query, selected_participant_change,
)
from eureka.tools.domain_tools import LOCAL_TOOLS
from eureka.agent.telemetry import log_fields, task_log_context
from eureka.agent.context_usage import capture_context_usage
from eureka.tasks.context_usage import persist_context_usage
from eureka.tasks.message_activity import runtime_activity
from eureka.ops import detail
from eureka.ops.collector import task_event, diagnose
from eureka.tasks.session_memory import load_session, resolve_document, resolve_reference, store_turn
from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.dws_docs import is_dingtalk_doc_url
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND
from eureka.workplace.entities import Candidate, Resolution
from eureka.tasks.agent_calendar import CalendarReadOutcome
from eureka.tasks.agent_directory import ContactReadOutcome, GroupReadOutcome
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_REPLY, stage_calendar_message
from eureka.tasks.contact_read_reply import stage_lookup_reply
from eureka.tasks.leases import discard_model_question, has_earlier_reply
from eureka.tasks.model_read_outcomes import ReadOutcome
from eureka.tasks.onboarding_cards import onboarding_kind
from eureka.tasks.model_tool_executors import ToolCapabilities, ToolContext, execute_tool
from eureka.tasks.profile_check import finish_profile_reply, record_profile_check
from eureka.tasks.quoted_write import decode_question, decode_request_question
from eureka.tasks.request_context import RequestContext
from eureka.tasks.question_card import (
    RESET_TIME_ANSWER, question_card_params, question_choice_source, question_reset_source,
)
from eureka.tasks.selection_routing import (
    explicit_meeting_choice, recent_calendar_reference, refers_to_recent_meeting,
    resolve_recent_contact_disambiguation, selected_meeting_proposal,
)
from eureka.tasks.todo_read_reply import MCP_TEMPLATE as TODO_MCP_REPLY, TEMPLATE as TODO_REPLY, stage_todo_message
from eureka.tasks.agent_outcomes import BatchHandoff, ConversationReplyOutcome, OfficeNoticeOutcome, WriteHandoff, VerifiedGoal
from eureka.tasks.reply_content import ReplyContent
from eureka.tasks.agent_execution import UNIFIED_READ_TOOL_IDS, execute_unified_agent_loop, saved_reply
from eureka.tasks.agent_message_search import observe_scoped_message_search
from eureka.tasks.agent_model_steps import DelegationChanged, take_followup
from eureka.tasks.agent_runtime import AgentContextError, open_agent_context, require_tool_dispatch
from eureka.tasks.agent_todo import TodoReadOutcome
from eureka.tasks.request_cancellation import CheckpointPaused, expire_paused_requests
from eureka.tasks.message_context import read_message_context, reference_scope, store_history_context, store_message_context
from eureka.tasks.message_neighbors import read_message_neighbors, requested_position
from eureka.tools.ask_user_question import ASK, ASK_USER_QUESTION, ask_user_question
from eureka.tasks import goal_controller, goal_continuation, memory_clear
from eureka.tasks.pending_question import (
    PENDING_QUESTION_TTL,
    PendingQuestion, discard_expired_pending_questions, load_pending, claim_pending, store_pending_question,
)
from eureka.tasks.meeting_draft import DRAFT_NOT_EDIT, handle_meeting_draft_edit
from eureka.tasks.message_todo import draft_history_todo, draft_message_todo
from eureka.tasks.todo_jobs import bind_agent_todo_request
from eureka.tasks.ai_card_stream import (
    close_interrupted_progress_card, interruption_notice, query_summary,
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID, escape_card_markdown,
)
from eureka.tasks.batch_selection import (
    CALENDAR_BATCH_KINDS, TODO_BATCH_KINDS, MeetingSelectionAlreadyOpen, stage_batch_selection,
)
from eureka.tasks.calendar_context import read_calendar_context, store_calendar_context
from eureka.tasks.calendar_reschedule import (
    build_reschedule_question, is_reschedule_event, selected_reschedule_proposal,
)
from eureka.tasks.calendar_read_scenes import CalendarSceneNotice, read_calendar_scene
from eureka.tasks.calendar_read_reply import (
    PRIVATE_NOTICE, format_calendar_reply, literal_calendar_card_text, ordered_calendar_events, stage_calendar_notice,
    stage_calendar_reply,
)
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND, bind_calendar_request
from eureka.tasks.contact_read_reply import format_contact_reply, stage_contact_reply
from eureka.tasks.document_content import DocumentReadOutcome, format_composed_document_reply
from eureka.tools.group_tools import GROUP_MESSAGES, MESSAGE_SEARCH
from eureka.tools.doc_tools import DOC_SEARCH, FIND_DOC_COMMAND
from eureka.tasks.group_history_summary import GroupHistoryOutcome, read_group_history, read_referenced_message
from eureka.tasks.group_messages_reply import (
    displayed_message_sections, displayed_history_sections,
    format_group_messages_reply,
    group_card_summary,
    format_message_search_reply,
    stage_group_messages_reply,
    stage_message_search_reply,
)
from eureka.tasks.group_read_reply import TEMPLATE as GROUP_READ_REPLY, format_group_reply, stage_group_reply
from eureka.tasks.contact_read_reply import TEMPLATE as CONTACT_READ_REPLY
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, profile_subject
from eureka.tasks.todo_read_reply import format_todo_reply, stage_todo_reply, todo_result_is_authorized
from eureka.tasks.write_progress import read_write_progress
from eureka.tools.gateway import SELF_PROFILE_TOOL, MessageSearchOutcome, ReadResult, invoke


@dataclass(frozen=True)
class _MessageSearchOutcome:
    outcome: MessageSearchOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)
    todo_selection: bool = False


def _short_text(text: str, limit: int = 300) -> str:
    cleaned = " ".join(str(text).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _remember_read(conn, lease, principal, cipher, result, *, card=False):
    if (isinstance(result, ReadOutcome) and result.turn
            and (result.status == "ok" or (
                result.turn.document_query is not None and result.status in {"partial", "no_match"}
            ))):
        template, turn = result.template, result.turn
    elif isinstance(result, CalendarReadOutcome) and result.result.status in {"ok", "no_match"}:
        template = CALENDAR_REPLY
        turn = ReadTurn("calendar", dates=tuple(day.isoformat() for day in result.date_range or ()),
                        references=tuple(("E", ev.ref, f"{ev.start} {ev.summary}") for ev in
                                         ordered_calendar_events(result.result, result.date_range)[:10]))
    elif isinstance(result, TodoReadOutcome) and result.result.status in {"ok", "no_match"}:
        template = TODO_MCP_REPLY if result.result.coverage == "personal_org" else TODO_REPLY
        todo_dates = tuple(day.isoformat() for day in (result.due_range or ()) if day is not None)
        turn = ReadTurn("todos", done=result.is_done, dates=todo_dates,
                        references=tuple(("T", item.ref, item.subject)
                                         for item in result.result.items[:min(result.display_limit, 10)])
                        if result.result.mcp_credential_ref is None else ())
    elif isinstance(result, GroupHistoryOutcome) and result.outcome.status in {"ok", "partial"}:
        template = GROUP_READ_REPLY
        dates = tuple(day.isoformat() for day in result.outcome.date_range or ())
        groups = (result.outcome.group_name,) if result.outcome.group_name else ()
        excerpts = [
            " ".join(part for part in (
                ev.occurred_at.astimezone(CALENDAR_ZONE).strftime("%Y-%m-%d %H:%M") if ev.occurred_at else "",
                f"{ev.title}: {ev.snippet}" if ev.title else ev.snippet,
            ) if part)
            for ev in result.outcome.messages[-5:]
            if ev.snippet
        ]
        summary = _short_text(" | ".join(excerpts)) if excerpts else ""
        items = [item for section in displayed_history_sections(result.outcome).values() for item in section]
        refs = []
        if items and groups and result.outcome.status == "ok" and all(it.scope == items[0].scope for it in items):
            refs.append(("G", items[0].scope.container_ref, groups[0]))
            refs.extend(("M", item.resource_ref, _short_text(f"{i}. {item.title or ''} {item.snippet}", 48)) for i, item in enumerate(items[:10], 1))
        turn = ReadTurn("messages", dates=dates, groups=groups, summary=summary, references=tuple(refs))
    elif isinstance(result, _MessageSearchOutcome) and result.outcome.status in {"ok", "partial"}:
        result = replace(result, outcome=reference_scope(result.outcome))
        template = GROUP_READ_REPLY
        dates = tuple(day.isoformat() for day in result.outcome.date_range or ())
        groups = (result.outcome.group_name,) if result.outcome.group_name else ()
        excerpts = [
            " ".join(part for part in (
                f"[{hit.conversation_title}]" if hit.conversation_title else "",
                hit.occurred_at.astimezone(CALENDAR_ZONE).strftime("%Y-%m-%d %H:%M") if hit.occurred_at else "",
                f"{hit.sender}: {hit.snippet}".strip(),
            ) if part)
            for hit in result.outcome.hits[:5]
            if hit.snippet
        ]
        summary = _short_text(" | ".join(excerpts)) if excerpts else ""
        refs = []
        if result.outcome.status == "ok":
            hits = [hit for section in displayed_message_sections(result.outcome).values() for hit in section]
            if result.outcome.group_ref and groups:
                refs.append(("G", result.outcome.group_ref, groups[0]))
                refs.extend(("M", hit.open_message_id, _short_text(f"{i}. {hit.sender} {hit.snippet}", 48))
                            for i, hit in enumerate(hits[:10], 1) if result.outcome.keyword)
            elif result.outcome.keyword and all(
                not hit.single_chat and hit.open_conversation_id and hit.conversation_title and hit.open_message_id
                for hit in hits[:10]
            ):
                refs.extend(
                    ("M", hit.open_message_id,
                     _short_text(f"{i}. [{hit.conversation_title}] {hit.sender} {hit.snippet}", 48))
                    for i, hit in enumerate(hits[:10], 1)
                )
        turn = ReadTurn("messages", dates=dates, groups=groups, summary=summary, references=tuple(refs))
    elif isinstance(result, ContactReadOutcome) and result.result.status in {"resolved", "clarify"}:
        template = CONTACT_READ_REPLY
        turn = ReadTurn("contacts", summary=_short_text(result.query_name, limit=48),
                        references=tuple(("C", c.ref, c.label, c.hint) for c in result.result.candidates[:8]))
    elif isinstance(result, GroupReadOutcome) and result.enabled and result.result.status in {"resolved", "clarify"}:
        template = GROUP_READ_REPLY
        groups = tuple(c.label for c in result.result.candidates[:5] if c.label)
        turn = ReadTurn("groups", groups=groups, references=tuple(
            ("G", c.ref, c.label) for c in result.result.candidates[:5]))
    elif isinstance(result, WriteHandoff):
        if not actor_admitted(principal.actor, result.pilot.actor):
            return
        template = f"{result.kind}_handoff"
        turn = ReadTurn(f"{result.kind}_write", summary="已提议确认卡")
        store_turn(conn, lease, principal, cipher, result.credential_ref, turn, template, card=True)
        return
    elif isinstance(result, BatchHandoff):
        kind = getattr(result.spec, "kind", "")
        if kind in CALENDAR_BATCH_KINDS:
            domain = "calendar"
        elif kind in TODO_BATCH_KINDS:
            domain = "todo"
        else:
            return
        template = f"{domain}_batch_handoff"
        turn = ReadTurn(f"{domain}_write", summary="已提议批量确认卡")
        store_turn(conn, lease, principal, cipher, result.credential_ref, turn, template, card=True)
        return
    elif isinstance(result, ConversationReplyOutcome):
        # A conversation reply is not a verified office read or reference.
        template = result.template
        turn = ReadTurn("conversation", summary=_short_text(result.message),
                        dialogue_relation=result.dialogue_relation)
    elif isinstance(result, OfficeNoticeOutcome) and not isinstance(result, CalendarSceneNotice) \
            and result.ok and result.pending_question is None and result.message:
        template = result.template
        turn = ReadTurn("messages", summary=_short_text(result.message))
    else:
        return
    store_turn(conn, lease, principal, cipher, result.credential_ref, turn, template, card=card)


def _finish_read(conn, lease, principal, cipher, result: ReadOutcome, *, authorized):
    if result.template in PROFILE_REPLIES:
        code = "CredentialRevoked" if result.status == "OK" and not authorized else result.status
        record_profile_check(conn, lease, code)
        finish_profile_reply(conn, lease, code)
    else:
        _, body = result.render(authorized)
        credential = result.credential_ref if authorized else None
        if result.template == CALENDAR_REPLY:
            stage_calendar_message(conn, lease, principal, body, credential, cipher)
        elif result.template == TODO_REPLY:
            stage_todo_message(conn, lease, principal, body, credential, cipher)
        else:
            stage_lookup_reply(conn, lease, principal, body, credential, cipher,
                               template=result.template, group_kind=result.group_kind)
    discard_model_question(conn, lease)


_LAST_RESET_NS = 0


def _next_reset_suffix() -> str:
    global _LAST_RESET_NS
    now_ns = time.time_ns()
    _LAST_RESET_NS = now_ns if now_ns > _LAST_RESET_NS else _LAST_RESET_NS + 1
    return f"_r{_LAST_RESET_NS:x}"


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher, *,
                        oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None,
                        todo_mcp=None, dws_mcp=None, form_card_enabled=False,
                        ai_card_sender=None, card_sender=None,
                        ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
                        ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY, message_search_followup=False,
                        conditional_todo_mode=None, auto_authorize=False, activity_enabled=False):
    if isinstance(planner, ChatPlanner):
        goal_continuation.enqueue_verified(conn, tenant, installation, cipher, question_cipher)
    return _process(conn, tenant, installation, cipher, command="model_query",
                    planner=planner, question_cipher=question_cipher, oauth=oauth,
                    calendar_actor=calendar_actor, calendar_pilot=calendar_pilot, todo_pilot=todo_pilot,
                    todo_mcp=todo_mcp, dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
                    ai_card_sender=ai_card_sender, card_sender=card_sender,
                    ai_card_template_id=ai_card_template_id,
                    ai_card_content_key=ai_card_content_key, auto_authorize=auto_authorize, activity_enabled=activity_enabled)


def _stage_auto_authorize(conn, lease) -> bool:
    """Queue a private /authorize child task and park an undispatched query in WAITING_AUTH."""
    actor, conversation, kind, cmd = _require_owner(conn, lease)
    if kind != "private" or cmd != "model_query":
        return False
    event_key = f"auto-auth:{lease.task_id}"
    inserted = conn.execute("""
        INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                 conversation_kind, command)
        VALUES (%s,%s,%s,%s,%s,'private','authorize')
        ON CONFLICT DO NOTHING RETURNING event_key
    """, (lease.tenant, lease.installation, event_key, actor, conversation)).fetchone()
    if inserted is None:
        return False
    child_task_id = uuid4()
    conn.execute("""
        INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status, trace_id)
        VALUES (%s,%s,%s,%s,'QUEUED',%s)
    """, (lease.tenant, lease.installation, event_key, child_task_id, lease.trace_id or lease.task_id))
    conn.execute("""
        INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)
    """, (lease.tenant, lease.installation, child_task_id))
    preserved = conn.execute("""
        SELECT 1 FROM eureka_secrets.model_questions
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
          AND dispatched_at IS NULL AND expires_at>clock_timestamp()
    """, lease.key).fetchone()
    if preserved is not None:
        conn.execute("UPDATE tasks SET status='WAITING_AUTH' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                     lease.key)
    else:
        conn.execute("DELETE FROM eureka_secrets.model_questions WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                     lease.key)
        conn.execute("UPDATE tasks SET status='FAILED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                     lease.key)
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    return True


def _is_undispatched_onboarding_greeting(conn, lease, principal, question_cipher) -> bool:
    if question_cipher is None:
        return False
    row = conn.execute("""
        SELECT ciphertext FROM eureka_secrets.model_questions
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
          AND dispatched_at IS NULL AND expires_at>clock_timestamp()
    """, lease.key).fetchone()
    if row is None:
        return False
    try:
        packed = question_cipher.open_question(principal, lease.task_id, row[0])
        question, quoted = decode_question(packed)
    except (PermissionError, ValueError):
        return False
    kind = onboarding_kind(question) if quoted is None else None
    if kind:
        diagnose(lease, "routing", kind)
    return kind is not None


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
        continuation = None
        if handoff.continuation is not None:
            continuation = cipher.seal_goal_continuation(
                principal, child_task_id, json.dumps(handoff.continuation, ensure_ascii=False),
            )
        goal_controller.transition(conn, lease, "PROPOSAL_QUEUED", child=child_task_id, continuation=continuation)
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
        task_event(lease, "ops_task_result", status)
        goal_controller.publish_result(conn, lease)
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


def _take_pending_progress(conn, lease):
    """Fence the last progress update before I/O, including ambiguous transport outcomes."""
    with conn.transaction():
        _require_owner(conn, lease)
        return conn.execute("""
            UPDATE tasks SET ai_progress_reserved=false
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
              AND ai_progress_reserved AND NOT read_card_dispatched
            RETURNING task_id
        """, lease.key).fetchone() is not None


def _deliver_read_via_ai_card(conn, lease, principal, cipher, result, stream: AICardStreamReporter | None,
                              *, command: str) -> bool:
    """For pure read outcomes with an active AI card, overwrite the card in place after re-checking grant."""
    if stream is None or not stream.started:
        return False

    def remember_card(authorized):
        if command == "model_query" and authorized and not stream.final_delivery_unknown:
            _remember_read(conn, lease, principal, cipher, result, card=True)

    if isinstance(result, ReadOutcome):
        with conn.transaction():
            authorized = result.is_authorized(conn, principal, cipher)
        summary, body = result.render(authorized)
        if result.render_card_body is not None:
            body = result.render_card_body(authorized)
        completed = authorized and result.status != "group_not_found"
        if not completed:
            diagnose(lease, "result_check", "group_not_found" if authorized else "credential_revoked")
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=not completed):
            return False
        with conn.transaction():
            remember_card(completed)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if completed else "FAILED", command=command)
        return True

    if isinstance(result, OfficeNoticeOutcome):
        with conn.transaction():
            current = cipher.credential_is_current(conn, principal, result.credential_ref)
        body = result.message if current else "个人授权已失效，请重新授权后再试。"
        if isinstance(result, CalendarSceneNotice):
            body = literal_calendar_card_text(body)
        ok = result.ok and current
        if not current:
            diagnose(lease, "result_check", "credential_revoked")
        card_title = "查询未完成" if not ok else ("等待补充" if result.pending_question else "已完成查询")
        if not _dispatch_final_card(conn, lease, stream, card_title, body, failed=not ok):
            return False
        with conn.transaction():
            if result.pending_question is None:
                remember_card(ok)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if ok else "FAILED", command=command)
        return True

    if isinstance(result, TodoReadOutcome):
        with conn.transaction():
            _reserve_final_card(conn, lease)
            authorized = todo_result_is_authorized(conn, principal, result.result, result.credential_ref, cipher)
        body = escape_card_markdown(format_todo_reply(
            result.result, authorized=authorized, is_done=result.is_done,
            due_range=result.due_range, filter_label=result.filter_label,
            display_limit=result.display_limit, titles_only=result.titles_only,
        ))
        summary = query_summary("待办", result.result.status, authorized)
        if not stream.finish_with_result(summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            remember_card(authorized)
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
        summary = query_summary("通讯录", result.result.status, authorized)
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            remember_card(authorized)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, GroupReadOutcome):
        with conn.transaction():
            authorized = (result.enabled
                          and result.result.status in {"resolved", "clarify", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, result.credential_ref))
        body = format_group_reply(result.result, authorized=authorized, enabled=result.enabled)
        summary = query_summary("群聊", result.result.status, authorized)
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            remember_card(authorized)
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
        if result.summarize:
            summary = "已整理群讨论要点" if authorized else "群讨论整理未完成"
        else:
            summary = "已读取群历史消息" if authorized else "群历史消息读取未完成"
        if authorized:
            summary = group_card_summary(result.outcome.status, result.outcome.messages, summary)
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            if authorized and not stream.final_delivery_unknown:
                store_history_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      card_accepted=True, summarize=result.summarize)
            remember_card(authorized)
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
        summary = "请选择要转为待办的消息" if result.todo_selection else "已定位相关消息"
        if authorized:
            summary = group_card_summary(result.outcome.status, result.outcome.hits, summary)
        else:
            summary = "消息搜索未完成"
        if not _dispatch_final_card(conn, lease, stream, summary, body, failed=(not authorized)):
            return False
        with conn.transaction():
            if authorized and not stream.final_delivery_unknown:
                store_message_context(conn, lease, principal, result.outcome, result.credential_ref, cipher,
                                      card_accepted=True, todo_selection=result.todo_selection)
                if result.todo_selection:
                    goal_controller.transition(conn, lease, "WAITING_SELECTION")
            remember_card(authorized)
            _finish_task_without_outbox(conn, lease, stream, status="SUCCEEDED" if authorized else "FAILED", command=command)
        return True

    if isinstance(result, CalendarReadOutcome):
        calendar, credential_ref, date_range = result.result, result.credential_ref, result.date_range
        with conn.transaction():
            authorized = (calendar.status in {"ok", "no_match", "partial"}
                          and cipher.credential_is_current(conn, principal, credential_ref))
        body = format_calendar_reply(calendar, authorized=authorized, date_range=date_range, card=True,
                                     presentation=result.presentation)
        summary = query_summary("视频会议" if getattr(calendar, "video_only", False) else "日程", calendar.status, authorized)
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
            remember_card(authorized)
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
             dws_mcp=None, form_card_enabled=False, ai_card_sender=None, card_sender=None,
             ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
             ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY, auto_authorize=False, activity_enabled=False):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=command, seconds=120)
        if lease is None:
            return None
        cleanup_sender = card_sender or ai_card_sender
        if ai_card_sender and command == "model_query" and has_earlier_reply(conn, lease):
            # Keep the final reply behind an earlier pending text instead of overtaking it via a card.
            ai_card_sender = None
        dispatched, checkpoint_paused, previous_progress = conn.execute("""
            SELECT read_card_dispatched, checkpoint_paused, ai_progress_reserved FROM tasks
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, lease.key).fetchone()
        if dispatched:
            _finish_task_without_outbox(conn, lease, None, status="UNKNOWN", command=command)
            return lease.task_id
    progress = AICardStreamReporter(
        None if previous_progress or checkpoint_paused or lease.reclaimed else ai_card_sender,
        lease.actor, lease.task_id,
        template_id=ai_card_template_id, content_key=ai_card_content_key,
        before_step=lambda *, first: _reserve_progress_step(conn, lease, first=first),
    )

    progress.trace_target = detail.for_job(lease)

    def close_pending(*, handling_error=False):
        if cleanup_sender is None:
            return
        try:
            if _take_pending_progress(conn, lease):
                close_interrupted_progress_card(cleanup_sender, lease.task_id, ai_card_content_key)
        except PermissionError:
            if not handling_error:
                raise
            # A replacement worker or the cancellation outbox owns the card.
            logging.getLogger(__name__).info("Progress cleanup skipped after lease loss")

    doc_progress = None
    if (command == "model_query" and lease.kind == "private" and cleanup_sender is not None
            and callable(getattr(cleanup_sender, "send_private_progress", None))
            and callable(getattr(cleanup_sender, "recall_private_messages", None))):
        from eureka.agent.doc_summary import DocSummaryProgressTracker
        doc_progress = DocSummaryProgressTracker(cleanup_sender, lease.actor)
    try:
        if previous_progress and not checkpoint_paused:
            close_pending()
        with task_log_context(lease), capture_context_usage() as usage, runtime_activity(
                conn, lease, enabled=activity_enabled and command == "model_query"):
            result, stream = _read(
                conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
                calendar_pilot, todo_pilot, todo_mcp, dws_mcp=dws_mcp,
                form_card_enabled=form_card_enabled, stream=progress, card_sender=cleanup_sender,
                doc_progress=doc_progress,
            )
        if command == "model_query" and usage.snapshot() is not None:
            # Numeric metadata belongs to this exact leased task, not the user session.
            # Persist before staging an Outbox result so another worker can render it.
            with conn.transaction():
                _require_owner(conn, lease)
                persist_context_usage(conn, lease, usage.snapshot())
        if progress.attempted and not progress.started:
            close_pending()
        if (progress.started and (stream is None or isinstance(result, (WriteHandoff, BatchHandoff)))
                and _take_pending_progress(conn, lease)):
            if isinstance(result, (WriteHandoff, BatchHandoff)):
                progress.finish_with_result("已生成提议", "尚未执行写入，请查看后续确认消息。")
            elif isinstance(result, OfficeNoticeOutcome) and result.pending_question:
                if result.pending_question.interruption:
                    progress.finish_with_result("任务中断", "本轮未执行写入。请查看下一条消息中的进度和恢复方式。", failed=True)
                else:
                    progress.finish_with_result("等待补充", "请在私聊中回答接下来的问题。")
            else:
                progress.finish_with_result("本轮结束", "请查看后续回复。")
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
        with goal_controller.finish_turn(conn, lease, command):
            actor = profile_subject(conn, lease)
            principal = Principal(tenant, installation, actor)
            if isinstance(result, VerifiedGoal):
                # The write worker has already staged the verified receipt in the private outbox.
                ok = cipher.credential_is_current(conn, principal, result.credential_ref)
                _finish_task_without_outbox(conn, lease, None, status="SUCCEEDED" if ok else "FAILED",
                                            command=command)
                return lease.task_id
            if command == "model_query" and not (isinstance(result, BatchHandoff) and result.replaces):
                # A draft replacement is scoped by its delivered, encrypted batch, not session memory.
                _remember_read(conn, lease, principal, cipher, result)
            if isinstance(result, ReadOutcome):
                _finish_read(conn, lease, principal, cipher, result,
                             authorized=result.is_authorized(conn, principal, cipher))
                return lease.task_id
            if isinstance(result, (WriteHandoff, BatchHandoff)) and not memory_clear.handoff_context_current(
                conn, lease.key,
            ):
                diagnose(lease, "handoff", "context_reset")
                result = OfficeNoticeOutcome(
                    "原任务的短期上下文已重置，未生成新的确认卡。此前已发出的业务确认卡和已执行的操作不受影响。",
                    result.credential_ref, ok=False, template=PRIVATE_NOTICE,
                )
            if isinstance(result, WriteHandoff):
                if _handoff_write_proposal(conn, lease, principal, result, cipher):
                    return lease.task_id
                result = ReadResult(ProfileCheck("CredentialRevoked"))
            if isinstance(result, BatchHandoff):
                blocked_by_open_card = False
                try:
                    if stage_batch_selection(conn, lease, principal, result.credential_ref,
                                             result.spec, result.active_cipher, replaces=result.replaces,
                                             refresh_from=result.refresh_from):
                        return lease.task_id
                except MeetingSelectionAlreadyOpen:
                    blocked_by_open_card = True
                if blocked_by_open_card:
                    diagnose(lease, "handoff", "selection_open")
                    result = OfficeNoticeOutcome(
                        "当前私聊已有一张待选人的会议卡，请先在原卡选人或取消。这次没有另开一张。",
                        result.credential_ref, ok=False, template=PRIVATE_NOTICE,
                    )
                elif result.replaces is not None:
                    diagnose(lease, "handoff", "selection_expired")
                    result = OfficeNoticeOutcome(
                        "这张选人卡已被提交、替换或失效，本次未修改。请查看最新卡片。",
                        result.credential_ref, ok=False, template=PRIVATE_NOTICE,
                    )
                else:
                    result = ReadResult(ProfileCheck("CredentialRevoked"))
            if isinstance(result, OfficeNoticeOutcome):
                if result.cancelled:
                    goal_controller.transition(conn, lease, "CANCELLED")
                if result.pending_question is not None:
                    store_pending_question(conn, lease, principal, result.credential_ref, cipher,
                                                result.pending_question)
                stage_calendar_notice(conn, lease, principal, result.message, result.credential_ref, cipher,
                                      ok=result.ok, template=result.template)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, DocumentReadOutcome):
                authorized = (
                    result.status in {"ok", "no_match", "partial"}
                    and result.credential_ref is not None
                    and cipher.credential_is_current(conn, principal, result.credential_ref)
                )
                body = format_composed_document_reply(result, authorized=authorized)
                stage_lookup_reply(
                    conn, lease, principal, body, result.credential_ref if authorized else None,
                    cipher, template=GROUP_READ_REPLY, group_kind=result.group_kind,
                )
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            if isinstance(result, TodoReadOutcome):
                stage_todo_reply(conn, lease, principal, result.result, result.credential_ref, cipher,
                                 is_done=result.is_done, due_range=result.due_range, filter_label=result.filter_label,
                                 display_limit=result.display_limit, titles_only=result.titles_only)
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
                if result.todo_selection and cipher.credential_is_current(conn, principal, result.credential_ref):
                    goal_controller.transition(conn, lease, "WAITING_SELECTION")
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
                                     date_range=date_range, presentation=result.presentation)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
            status = result.check.status
            if status == "OK" and not cipher.credential_is_current(conn, principal, result.credential_ref):
                status = "CredentialRevoked"
            if (status == "CredentialRevoked" and command == "model_query"
                    and auto_authorize and getattr(oauth, "redirect_uri", None)):
                if _is_undispatched_onboarding_greeting(conn, lease, principal, question_cipher):
                    conn.execute("""
                        DELETE FROM eureka_secrets.model_questions
                        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                    """, lease.key)
                    finish_with_reply(conn, lease, template="help_v1", status="SUCCEEDED")
                    return lease.task_id
                if _stage_auto_authorize(conn, lease):
                    return lease.task_id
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
        elif progress.attempted:
            close_pending(handling_error=True)
        # A replacement worker or disabled installation owns the next transition.
        return None
    except Exception:
        # Keep the original error and checkpoint recovery semantics. Cancellation,
        # a replacement worker or an unavailable DB must not be bypassed.
        if progress.attempted:
            try:
                close_pending(handling_error=True)
            except Exception as cleanup_error:
                logging.getLogger(__name__).warning("Progress cleanup deferred (%s)", type(cleanup_error).__name__)
        raise
    finally:
        if doc_progress is not None:
            doc_progress.recall_all()
    return lease.task_id


def _resolved_selection_outcome(principal, memory, credential_ref, caps, *, explicit_ref: str | None = None):
    """Build a deterministic verified directory outcome from server-owned LoopMemory candidates."""
    if not memory:
        return None
    if explicit_ref:
        refs = [explicit_ref]
    else:
        refs = list(memory.facts.get("selected_candidates") or ())
    if not refs:
        return None
    contact_refs = [r for r in refs if r in memory.contacts]
    if contact_refs and len(contact_refs) == len(refs):
        if not caps.contact_search_enabled:
            return None
        candidates = tuple(
            Candidate(
                principal.tenant, principal.installation, "person",
                memory.contacts[r][0], memory.contacts[r][1],
                memory.contacts[r][2] if len(memory.contacts[r]) > 2 else "",
            )
            for r in contact_refs
        )
        status = "resolved" if len(candidates) == 1 else "clarify"
        return ContactReadOutcome(ContactSearchResult(Resolution(status, candidates)), credential_ref, candidates[0].label)
    group_refs = [r for r in refs if r in memory.groups]
    if group_refs and len(group_refs) == len(refs):
        if not caps.group_search_enabled:
            return None
        candidates = tuple(
            Candidate(
                principal.tenant, principal.installation, "group",
                memory.groups[r][0], memory.groups[r][1],
                memory.groups[r][2] if len(memory.groups[r]) > 2 else "",
            )
            for r in group_refs
        )
        status = "resolved" if len(candidates) == 1 else "clarify"
        return GroupReadOutcome(Resolution(status, candidates), credential_ref, enabled=caps.group_search_enabled)
    return None


def _previous_message(conn, lease, execution, cipher, position, oauth, dws_mcp,
                      question_cipher, todo_pilot, step, prior=None, *, read_only=False, source_group=None,
                      subject=None, due_time=None, assignment_ctx=None):
    """Resolve the model-selected position against accepted evidence and re-read by trusted scope."""
    context = read_message_context(conn, lease, execution, cipher, position=position,
                                   source_task=prior.task if prior else None)
    if prior and context and context["message_id"] != prior.resource:
        raise PlanningFailed("message reference changed")
    payload = None
    if context:
        ref, mid = context["group_ref"], context["message_id"]
        approved = dws_mcp.composed_group_ref if dws_mcp and dws_mcp.composed_read_enabled else None
        if any(scope and scope != ref for scope in (approved, source_group)):
            raise PlanningFailed("message outside group scope")
        if read_only:
            outcome = read_referenced_message(
                conn, lease, execution, oauth=oauth, dws_mcp=dws_mcp, question_cipher=question_cipher,
                group_ref=ref, group_name=context["arguments"]["group_name"], message_id=mid,
                step_no=step, step_limit=MAX_UNIFIED_LOOP_STEPS,
            )
            if outcome.status == "ok":
                return GroupHistoryOutcome(outcome, execution.credential_ref), None
        elif context.get("from_history"):
            proposal = GROUP_MESSAGES.parse_arguments(context["arguments"])
            outcome = read_group_history(conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                                         question_cipher=question_cipher, expected_group_ref=ref, group_id=ref,
                                         step_no=step, step_limit=MAX_UNIFIED_LOOP_STEPS)
            payload = draft_history_todo(outcome, group_ref=ref, message_id=mid,
                                         subject=subject, due_time=due_time)
        else:
            proposal = MESSAGE_SEARCH.parse_arguments(context["arguments"])
            outcome = observe_scoped_message_search(conn, oauth, lease, execution, proposal,
                                                    question_cipher, dws_mcp, group_ref=ref, step_no=step,
                                                    step_limit=MAX_UNIFIED_LOOP_STEPS)
            hits = tuple(h for h in outcome.hits if h.open_message_id == mid
                         and h.open_conversation_id == ref and not h.single_chat)
            if outcome.status == "ok" and outcome.group_ref == ref and len(hits) == 1:
                payload = draft_message_todo(replace(outcome, hits=hits), subject=subject, due_time=due_time)
    if not payload:
        diagnose(lease, "validation", "source_unverified")
        return OfficeNoticeOutcome("未能核实上一条消息，请重新搜索。", execution.credential_ref,
                                   ok=False, template=PRIVATE_NOTICE), None
    if assignment_ctx is not None:
        # Bind the roster only after the exact message and its original group were re-read.
        require_tool_dispatch(conn, lease, execution, cipher)
        assignment_ctx.stream.start_step("核验原消息所在群的全体成员")
        return execute_tool(replace(assignment_ctx, source_group=ref), ToolProposal(
            TODO_PROPOSE_TOOL, todo_subject=payload, todo_assign_source_group=True,
        ))
    return WriteHandoff("todo", payload, execution.credential_ref, todo_pilot), None


def _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
          calendar_pilot=None, todo_pilot=None, todo_mcp=None, *, dws_mcp=None,
          form_card_enabled=False, stream=None, card_sender=None, doc_progress=None):
    tool = SELF_PROFILE_TOOL
    if planner is not None:
        try:
            execution = open_agent_context(
                conn, lease, cipher, planner, question_cipher, oauth,
            )
        except AgentContextError as exc:
            return ReadResult(ProfileCheck(str(exc))), None
        principal = execution.principal
        actor = principal.actor
        credential_ref = execution.credential_ref
        question, checkpoint = execution.question, execution.checkpoint
        previous = resumed = None
        try:
            caps = ToolCapabilities.for_request(
                principal, oauth, calendar_actor=calendar_actor, calendar_pilot=calendar_pilot,
                todo_pilot=todo_pilot, todo_mcp=todo_mcp, dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
            )
            try:
                question, quote, sender_display_name = decode_request_question(question)
            except ValueError:
                return ReadResult(ProfileCheck("InvalidArgument")), None
            doc_command, _, doc_keyword = question.partition(" ")
            fixed_doc = (
                quote is None and doc_command == FIND_DOC_COMMAND
                and question_choice_source(execution.event_key) is None
                and question_reset_source(execution.event_key) is None
            )
            if fixed_doc:
                if not doc_keyword.strip():
                    return OfficeNoticeOutcome("请输入文档关键词，例如 /find-doc 周报。", credential_ref,
                                               ok=False, template=PRIVATE_NOTICE), None
                try:
                    doc_proposal = DOC_SEARCH.parse_arguments({"keyword": doc_keyword.strip()})
                except ValueError:
                    return OfficeNoticeOutcome("文档关键词无效，请缩短后重试。", credential_ref,
                                               ok=False, template=PRIVATE_NOTICE), None
                if not caps.doc_search_enabled:
                    message = ("当前环境未启用文档搜索。" if not dws_mcp or not dws_mcp.doc_search_enabled
                               else "当前账号未获准使用文档搜索。")
                    return OfficeNoticeOutcome(message, credential_ref, ok=False, template=PRIVATE_NOTICE), None
            if is_reschedule_event(execution.event_key) and quote is None:
                return build_reschedule_question(
                    conn, lease, execution, question, oauth=oauth, dws_mcp=dws_mcp, caps=caps,
                )
            reset_source = question_reset_source(execution.event_key)
            if reset_source is not None and quote is None:
                if (question == RESET_TIME_ANSWER and caps.calendar_write_enabled
                        and oauth is not None and question_cipher is not None):
                    template = os.getenv("EUREKA_RESCHEDULE_TEMPLATE_ID", "").strip()
                    suffix = _next_reset_suffix()
                    with conn.transaction():
                        params = question_card_params(
                            conn, principal, reset_source, oauth.cipher, question_cipher,
                            reset_button=bool(template), field_suffix=suffix,
                        )
                    if (params is not None and card_sender is not None
                            and callable(getattr(card_sender, "update_form_card", None))):
                        updated = card_sender.update_form_card(
                            out_track_id=params["question_id"],
                            card_param_map=params,
                            update_card_data_by_key=False,
                        )
                        logging.getLogger(__name__).info(
                            "reschedule_card_reset_in_place",
                            extra=log_fields("reschedule_card_reset_in_place", outcome=updated),
                        )
                return VerifiedGoal(credential_ref), None
            card_source = question_choice_source(execution.event_key)
            if card_source and (quote is not None or not checkpoint):
                return ReadResult(ProfileCheck("InvalidArgument")), None
            resumed = None if card_source else goal_continuation.load_verified(conn, lease, execution, cipher)
            draft_step_offset = 0
            if not (card_source or quote or resumed):
                edited_draft = handle_meeting_draft_edit(
                    conn, lease, execution, cipher, question, caps=caps, pilot=calendar_pilot,
                    oauth=oauth, dws_mcp=dws_mcp, planner=planner, checkpoint=checkpoint,
                    sender=card_sender,
                )
                if edited_draft is DRAFT_NOT_EDIT:
                    draft_step_offset = 1
                    checkpoint = take_followup(
                        conn, lease, principal, question_cipher, credential_ref,
                        step_no=2, step_limit=MAX_UNIFIED_LOOP_STEPS, enforce_token_budget=False,
                    )
                    if not checkpoint:
                        raise PlanningFailed("draft interpretation checkpoint unavailable")
                    execution = replace(execution, checkpoint=checkpoint)
                elif edited_draft is not None:
                    return edited_draft
            if resumed:
                question = resumed.goal
            position = requested_position(question) if not (quote or card_source or resumed) else None
            if position is not None:
                return read_message_neighbors(
                    conn, lease, execution, cipher, position=position, enabled=caps.group_messages_enabled,
                    oauth=oauth, dws_mcp=dws_mcp, question_cipher=question_cipher, stream=stream,
                )
            request_ctx = RequestContext.from_private(
                lease, principal, question,
                received_at=execution.received_at, quoted_write=quote, sender_display_name=sender_display_name,
            )

            if checkpoint and quote is None and not card_source and not resumed and not fixed_doc:
                scene = read_calendar_scene(
                    conn, lease, replace(execution, question=question), oauth=oauth, cipher=cipher,
                    question_cipher=question_cipher, calendar_actor=calendar_actor,
                    calendar_enabled=caps.calendar_enabled, stream=stream,
                )
                if scene is not None:
                    return scene

            session = conversation = None
            suspended = ()
            step_offset = draft_step_offset
            if quote is not None:
                if quote.credential_ref is not None and quote.credential_ref != credential_ref:
                    return ReadResult(ProfileCheck("CredentialRevoked")), None
                if quote.kind != "clarify" and not (caps.calendar_write_enabled if quote.kind == "calendar" else caps.todo_write_enabled):
                    return ReadResult(ProfileCheck("PermissionDenied")), None
            elif checkpoint and not resumed and not fixed_doc:
                session = load_session(conn, lease, execution, cipher, caps)
                tasks, picker = load_pending(conn, lease, execution, cipher, source_task=card_source)
                enabled = {k for k, v in caps.to_planner_kwargs().items() if v}
                suspended = tuple(t for t in tasks if set((t.loop_state or {}).get("permissions", ())) <= enabled
                                  and (t.business_tool == "agent" or
                                       (t.business_tool == CALENDAR_PROPOSE_TOOL and caps.calendar_write_enabled) or
                                       (t.business_tool == TODO_PROPOSE_TOOL and caps.todo_write_enabled)))
                previous = (next((t for t in suspended if t.call_id == str(card_source)), None)
                            if card_source and not picker else suspended[0] if suspended else None)
                if card_source and not previous and not picker:
                    diagnose(lease, "resume", "resume_expired")
                    return OfficeNoticeOutcome("所选任务已过期或不可用。", credential_ref,
                                               ok=False, template=PRIVATE_NOTICE), None
                if card_source and question == RESET_TIME_ANSWER:
                    # Reissue with fresh signed controls. Never extend the draft's deadline,
                    # pass stale picker values to the planner or dispatch a calendar tool.
                    if (not caps.calendar_write_enabled or previous.business_tool != "agent"
                            or not previous.asked or len(previous.asked.questions) != 1
                            or previous.asked.questions[0].get("parameter") != "reschedule_time"
                            or not claim_pending(conn, lease, execution, cipher, previous)):
                        diagnose(lease, "resume", "reschedule_expired")
                        return OfficeNoticeOutcome("换时间请求已失效。", credential_ref,
                                                   ok=False, template=PRIVATE_NOTICE), None
                    return OfficeNoticeOutcome(
                        "已清空时间。请重新选择，或直接回复新的日期和时间。", credential_ref,
                        template=PRIVATE_NOTICE, pending_question=replace(previous, call_id=str(lease.task_id)),
                    ), None
                if picker:
                    choice = picker.asked.selection(question)
                    if choice and len(choice) == 1:
                        selected = picker.task_choices.get(choice[0]["ref"])
                        previous = next((t for t in suspended if t.call_id == selected), None)
                        if not previous:
                            diagnose(lease, "resume", "resume_expired")
                            return OfficeNoticeOutcome("所选任务已过期或不可用。", credential_ref,
                                                       ok=False, template=PRIVATE_NOTICE), None
                        # Replay the ambiguous utterance, never reinterpret a task letter as an answer.
                        suspended = (previous,)
                        question = picker.goal
                        request_ctx = replace(request_ctx, question=question)
                    elif card_source:
                        return OfficeNoticeOutcome("请选择有效任务；原任务仍可继续。", credential_ref,
                                                   ok=False, template=PRIVATE_NOTICE), None
                conversation = ConversationContext(session, suspended, previous)
                request_ctx = replace(request_ctx, conversation=conversation)
                opening = onboarding_kind(question) if not suspended else None
                if opening:
                    diagnose(lease, "routing", opening)
                if opening and (
                    not getattr(planner, "runtime_turns", False)
                    or question.strip().casefold() == "/welcome"
                ):
                    # An authorized unified-runtime greeting is a normal REPLY decision.
                    # Keep explicit onboarding and legacy flows; unauthenticated greeting
                    # continues through the authorization onboarding path.
                    return ReadResult(ProfileCheck("Unsupported")), None
                if not suspended and caps.contact_search_enabled:
                    chosen = resolve_recent_contact_disambiguation(question, session, principal)
                    if chosen is not None:
                        return ContactReadOutcome(
                            ContactSearchResult(Resolution("resolved", (chosen,))),
                            credential_ref,
                            chosen.label,
                        ), None
                if stream is not None and (card_source or (previous and caps.form_card_enabled)):
                    # A follow-up already has a visible reply or selection card.
                    # Do not create another AI progress card just for this turn.
                    stream.silence_unstarted()
            memory = LoopMemory.restore(resumed.loop_state if resumed else None, caps)
            if resumed:
                request_ctx = replace(request_ctx, source_group_id=resumed.source_group)

            def lookup(key):
                if not conversation:
                    raise PlanningFailed("no conversation reference")
                return resolve_reference(conn, lease, execution, cipher, caps, conversation, key)

            def tool_context():
                doc_summarizer = None
                if caps.doc_summary_enabled and hasattr(planner, "_url") and hasattr(planner, "_model") and hasattr(planner, "_key"):
                    from eureka.agent.doc_summary import DocumentSummarizer
                    doc_summarizer = DocumentSummarizer.from_planner(planner)
                return ToolContext(conn, lease, credential_ref, cipher, oauth, stream, caps,
                                   calendar_actor, calendar_pilot, todo_pilot, todo_mcp, dws_mcp,
                                   previous.source_group if previous else request_ctx.source_group_id, question_cipher,
                                   received_at=execution.received_at, doc_summarizer=doc_summarizer,
                                   doc_progress=doc_progress)

            def dispatch(proposal, *, recent_node_id=None, message_step=None, participant_resume=None):
                if participant_resume is not None:
                    # The exact event and selected contact came from the scoped encrypted question,
                    # not a fresh planner proposal or the latest calendar list.
                    require_tool_dispatch(conn, lease, execution, cipher)
                    spec, names, pins = participant_resume
                    result, reporter = execute_tool(
                        replace(tool_context(), selected_staff=pins),
                        ToolProposal(CALENDAR_UPDATE_TOOL, calendar_modify=spec, calendar_attendee_names=names),
                    )
                else:
                    result, reporter = run_tool(proposal, recent_node_id=recent_node_id, message_step=message_step)
                if isinstance(result, ParticipantClarification):
                    outcome, _ = pause(result.asked)
                    if outcome.pending_question is not None:
                        pending = replace(outcome.pending_question, participant_change=result.state)
                        if len(pending.encode().encode()) > 18000:
                            return OfficeNoticeOutcome("参会人选择上下文过大，请缩小范围后重新发起。",
                                                       credential_ref, ok=False, template=PRIVATE_NOTICE), None
                        outcome = replace(outcome, pending_question=pending)
                    return outcome, None
                if checkpoint and isinstance(result, WriteHandoff) and goal_continuation.needs_continuation(memory, result):
                    saved = goal_continuation.snapshot(replace(continuation_context(None), participant_change=None), memory, result)
                    result = replace(result, continuation=saved)
                return result, reporter

            def run_tool(proposal, *, recent_node_id=None, message_step=None):
                if (proposal.tool_id == DOC_SEARCH.tool_id and "知识库" in question
                        and not (proposal.doc_folder and is_dingtalk_doc_url(proposal.doc_folder))):
                    prior_query = conversation.latest_document_query if conversation else None
                    suffix = ("我会沿用刚才的关键词，搜索该文件夹当前层级。"
                              if prior_query and prior_query.keyword else "我可以搜索该文件夹当前层级。")
                    return ConversationReplyOutcome(
                        ReplyContent("目前无法核实该知识库的完整检索范围。请提供其中具体文件夹的链接，"
                                     + suffix, emphasis=True),
                        credential_ref, template=PRIVATE_NOTICE, dialogue_relation="meta",
                    ), None
                require_tool_dispatch(conn, lease, execution, cipher)
                prior = lookup(proposal.context_ref) if proposal.context_ref else None
                if proposal.calendar_modify and refers_to_recent_meeting(question) and conversation:
                    recent = recent_calendar_reference(question, conversation)
                    if recent:
                        prior = lookup(recent)
                        proposal = replace(proposal, context_ref=recent, calendar_modify={
                            k: v for k, v in proposal.calendar_modify.items() if k != "target_summary"
                        })
                    elif proposal.previous_calendar:
                        latest_calendar = next((turn for _, turn in session.turns
                                                if turn.topic in {"calendar", "calendar_write"}), None)
                        if latest_calendar is not None and latest_calendar.topic == "calendar_write":
                            return OfficeNoticeOutcome(
                                "找不到刚才会议已核验的引用。请提供会议标题和日期，或重新查询后修改；本次未执行操作。",
                                credential_ref, ok=False, template=PRIVATE_NOTICE,
                            ), None
                if prior and prior.kind == "D":
                    if proposal.recent_doc_position not in (None, prior.position):
                        raise PlanningFailed("conflicting document position")
                    recent_node_id = prior.resource
                if prior and prior.kind == "E":
                    if not proposal.calendar_modify or len(prior.dates) != 2:
                        raise PlanningFailed("calendar reference unavailable")
                    proposal = replace(proposal, previous_calendar=False, calendar_modify={
                        **proposal.calendar_modify, "target_start_date": prior.dates[0], "target_end_date": prior.dates[1],
                        "context_refs": [prior.resource], "select_one": True,
                    })
                if prior and prior.kind == "T":
                    if not proposal.todo_manage:
                        raise PlanningFailed("todo reference unavailable")
                    proposal = replace(proposal, todo_manage={**proposal.todo_manage, "context_ref": prior.resource})
                if proposal.tool_id == PROGRESS:
                    return read_write_progress(conn, lease, execution, COMMANDS[proposal.progress_scope], cipher), None
                if message_step is not None and proposal.previous_message is None:
                    if not (caps.group_messages_enabled and checkpoint and prior and prior.kind == "M"):
                        raise PlanningFailed("message reference unavailable")
                    return _previous_message(conn, lease, execution, cipher, prior.position, oauth, dws_mcp,
                                             question_cipher, todo_pilot, message_step, prior, read_only=True,
                                             source_group=request_ctx.source_group_id)
                if proposal.previous_message is not None:
                    if not (caps.group_messages_enabled and caps.todo_write_enabled and checkpoint):
                        return ReadResult(ProfileCheck("PermissionDenied")), None
                    if prior and (prior.kind != "M" or prior.position != proposal.previous_message):
                        raise PlanningFailed("conflicting message position")
                    return _previous_message(conn, lease, execution, cipher, proposal.previous_message,
                                                  oauth, dws_mcp, question_cipher, todo_pilot, message_step or step_offset + 1, prior,
                                                  source_group=request_ctx.source_group_id,
                                                  subject=proposal.previous_message_subject,
                                                  due_time=proposal.previous_message_due_time,
                                                  assignment_ctx=tool_context() if proposal.todo_assign_source_group else None)
                if proposal.previous_calendar:
                    context = read_calendar_context(conn, lease, principal, credential_ref, cipher)
                    if not context or not caps.calendar_write_enabled or not proposal.calendar_modify:
                        diagnose(lease, "validation", "context_missing")
                        return OfficeNoticeOutcome("找不到可引用的上一条日历结果。", credential_ref, ok=False), None
                    start, end = context["dates"]
                    proposal = replace(proposal, calendar_modify={
                        **proposal.calendar_modify, "target_start_date": start, "target_end_date": end,
                        "context_refs": context["refs"], "select_one": True,
                    })
                node = recent_node_id
                if node is None and proposal.recent_doc_position is not None:
                    node = resolve_document(conn, lease, execution, cipher, caps, session, proposal.recent_doc_position)
                    if not node:
                        return OfficeNoticeOutcome("文档引用已失效，请重新搜索后选择。", credential_ref), None
                selected_staff = memory.contact_bindings()
                if prior and prior.kind == "C":
                    names = proposal.calendar_attendee_names or proposal.todo_executor_names
                    if prior.label not in names or (prior.label in selected_staff
                                                    and selected_staff[prior.label] != [prior.resource]):
                        raise PlanningFailed("contact selection conflict")
                    selected_staff[prior.label] = [prior.resource]
                if proposal.calendar_modify and proposal.calendar_modify.get("action") in {"add_attendees", "remove_attendees"}:
                    names, pins = [], {}
                    allowed = contact_detail_refs(memory, conversation)
                    for token in proposal.calendar_attendee_names:
                        if token.startswith("C-") or re.fullmatch(r"C[1-9][0-9]*", token):
                            if token not in allowed:
                                raise PlanningFailed("contact reference unavailable")
                            if token.startswith("C-"):
                                person = lookup(token)
                                if not person or person.kind != "C":
                                    raise PlanningFailed("contact reference unavailable")
                                uid, name = person.resource, person.label
                            else:
                                uid, name, _ = memory.contacts[token]
                            if uid not in pins.setdefault(name, []):
                                pins[name].append(uid)
                            names.append(name)
                        else:
                            names.append(token)
                    selected_staff.update(pins)
                    proposal = replace(proposal, calendar_attendee_names=tuple(dict.fromkeys(names)))
                if selected_staff:
                    proposal = replace(proposal,
                        calendar_attendee_names=tuple(memory.contact_name(n) for n in proposal.calendar_attendee_names),
                        todo_executor_names=tuple(memory.contact_name(n) for n in proposal.todo_executor_names),
                    )
                ctx = replace(tool_context(), recent_node_id=node, selected_staff=selected_staff)
                return execute_tool(ctx, proposal)

            def continuation_context(asked):
                if resumed:
                    return replace(resumed, asked=asked)
                if previous:
                    pending = previous.advance(question, execution.received_at, lease.task_id, asked)
                else:
                    binding = ("agent" if quote is None or quote.kind == "clarify" else
                               CALENDAR_PROPOSE_TOOL if quote.kind == "calendar" else TODO_PROPOSE_TOOL)
                    pending = PendingQuestion.start(question, execution.received_at, lease.task_id, asked, quote,
                                                    business_tool=binding)
                return pending

            def pause(asked=None, *, interruption=None, notice=None):
                pending = replace(continuation_context(asked), participant_change=None)
                if interruption and memory.read_cache:
                    memory.resuming_reads = True
                if pending.business_tool == "agent":
                    pending = replace(pending, loop_state=memory.snapshot())
                if interruption:
                    pending = replace(pending, interruption=interruption)
                if len(pending.history) >= 8 or len(pending.encode().encode()) > 18000:
                    diagnose(lease, "resume", "turn_limit")
                    return OfficeNoticeOutcome("本次请求已达到对话上限，请重新发起。", credential_ref,
                                               ok=False, template=PRIVATE_NOTICE), None
                return OfficeNoticeOutcome(notice or asked.render(), credential_ref, ok=not interruption,
                                           template=PRIVATE_NOTICE, pending_question=pending), None

            def ask(proposal):
                asked = proposal.user_questions
                if not asked or not asked.questions:
                    raise InvalidToolProposal("invalid question")
                return pause(asked)

            def start_goal():
                goal_controller.start_goal(conn, lease, execution, cipher, question,
                                           execution.received_at + PENDING_QUESTION_TTL)

            if not previous and not resumed:
                start_goal()
            if quote and quote.kind == "clarify":
                if quote.group_facts:
                    memory.facts.update(quote.group_facts)
                memory.record_group(quote.source_group, quote.group_name or "当前群聊")
                ask_tool = (
                    ask_user_question(candidates=memory.labels(), allow_preference_options=True)
                    if memory.labels() else ASK_USER_QUESTION
                )
                try:
                    initial_question = ask_tool.parse_arguments(quote.clarification)
                except ValueError:
                    raise PlanningFailed("invalid group clarification") from None
                return ask(initial_question)
            if previous and not card_source and len(suspended) > 1:
                matching = [task for task in suspended
                            if task.asked and task.asked.selection(question)]
                if len(matching) > 1:
                    keys = [key for key, task in conversation.task_index().items() if task in matching]
                    labels = conversation.task_labels()
                    selector = ask_user_question(candidates=labels).parse_arguments({
                        "questions": [{"question": "你要把刚才的回答用于哪个任务？",
                                       "candidate_refs": keys}],
                    }).user_questions
                    picker = PendingQuestion.start(question, execution.received_at, lease.task_id, selector,
                                                   business_tool="task_choice")
                    return OfficeNoticeOutcome(
                        selector.render(), credential_ref, template=PRIVATE_NOTICE,
                        pending_question=replace(picker, task_choices={
                            key: conversation.task_index()[key].call_id for key in keys
                        }),
                    ), None
            decision = None
            if resumed:
                if not checkpoint:
                    raise PlanningFailed("goal continuation needs a checkpoint")
                decision = planner.after_write(request_ctx, resumed, memory, caps,
                                               partial(checkpoint, observation_key=resumed.evidence_key))
                if decision.review:
                    goal_controller.record_review(conn, lease, 1)
                    return VerifiedGoal(credential_ref), None
                # Follow-up calls (including deferred tool disclosure) need the same time anchors and answers.
                request_ctx = replace(request_ctx, question=json.dumps({
                    "request": resumed.goal, "requested_at": resumed.requested_at, "history": resumed.history,
                    "quoted_message": resumed.quote, "quoted_at": resumed.quoted_at,
                }, ensure_ascii=False))
            if previous:
                for attempt in range(2):
                    memory = LoopMemory.restore(previous.loop_state, caps)
                    if (card_source or previous.interruption or previous.participant_change) and question.strip() == "取消":
                        claimed = claim_pending(conn, lease, execution, cipher, previous)
                        return OfficeNoticeOutcome("已取消本次请求。" if claimed else "该任务已处理或不可用。",
                                                   credential_ref, ok=claimed, cancelled=claimed, template=PRIVATE_NOTICE), None
                    if previous.participant_change and previous.business_tool == "agent":
                        choice = selected_participant_change(previous.participant_change, previous.asked, question)
                        if choice is not None and (card_source or len(suspended) == 1):
                            if not claim_pending(conn, lease, execution, cipher, previous):
                                return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                                           ok=False, template=PRIVATE_NOTICE), None
                            logging.getLogger(__name__).info("participant_selection_resumed", extra=log_fields(
                                "participant_selection_resumed", tool_id=CALENDAR_UPDATE_TOOL,
                                outcome="verified_selection", decision_source="workflow",
                            ))
                            return dispatch(None, participant_resume=choice)
                        if (card_source or choice is not None or previous.asked.selection(question)
                                or repeats_participant_query(previous.participant_change, question)):
                            return OfficeNoticeOutcome("仍未唯一确认参会人。请回复完整姓名、部门或选择原选项。未执行任何修改。",
                                                       credential_ref, ok=False, template=PRIVATE_NOTICE), None
                    if caps.calendar_write_enabled and previous.business_tool == "agent":
                        rescheduled = selected_reschedule_proposal(
                            previous, question, memory, now=execution.received_at,
                        )
                        if rescheduled is not None:
                            if not claim_pending(conn, lease, execution, cipher, previous):
                                return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                                           ok=False, template=PRIVATE_NOTICE), None
                            logging.getLogger(__name__).info("reschedule_slot_selected", extra=log_fields(
                                "reschedule_slot_selected", tool_id=CALENDAR_PROPOSE_TOOL,
                                outcome="verified_selection", decision_source="workflow",
                            ))
                            return dispatch(rescheduled)
                    if previous.asked and not previous.participant_change:
                        memory.select(previous.asked, question)
                    if (card_source and caps.calendar_write_enabled and caps.meeting_invite_enabled
                            and previous.business_tool == "agent"):
                        draft = selected_meeting_proposal(previous, question, memory, execution.received_at)
                        if draft and not goal_conflict(
                            draft, {**memory.facts, "goal_evidence": memory.evidence()},
                            execution.received_at.astimezone(CALENDAR_ZONE).date(),
                        ):
                            if not claim_pending(conn, lease, execution, cipher, previous):
                                return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                                           ok=False, template=PRIVATE_NOTICE), None
                            logging.getLogger(__name__).info("selected_meeting_resumed", extra=log_fields(
                                "selected_meeting_resumed", tool_id=CALENDAR_PROPOSE_TOOL,
                                outcome="verified_selection", decision_source="workflow",
                            ))
                            return dispatch(draft)
                    decision = planner.decide(request_ctx, caps=caps, checkpoint=checkpoint,
                                              pending_question=previous, loop_memory=memory)
                    logging.getLogger(__name__).info("pending_dialogue_decision", extra=log_fields(
                        "pending_dialogue_decision", outcome=("new_request" if decision.reason == "NEW_REQUEST"
                            else "switch" if decision.reason.startswith("SWITCH ")
                            else "cancel" if decision.reason == "CANCEL"
                            else "reply" if decision.kind == "REPLY" else "resume"),
                        tool_id=decision.tool_id,
                    ))
                    if card_source and (decision.kind == "REPLY" or decision.reason == "NEW_REQUEST"
                                        or decision.reason.startswith("SWITCH ")):
                        raise PlanningFailed("card selection cannot change the bound goal")
                    if not decision.reason.startswith("SWITCH "):
                        break
                    if attempt:
                        raise PlanningFailed("repeated task switch")
                    previous = conversation.task_index()[decision.reason.split()[1]]
                    conversation = ConversationContext(session, (previous,), previous)
                    request_ctx = replace(request_ctx, conversation=conversation)
                    step_offset = 1
                    checkpoint = take_followup(conn, lease, principal, question_cipher, credential_ref)
                    if not checkpoint:
                        raise PlanningFailed("missing switch checkpoint")
                if decision.reason == "NEW_REQUEST":
                    previous = decision = None
                    start_goal()
                    memory = LoopMemory.restore(None, caps)
                    conversation = ConversationContext(session)
                    request_ctx = replace(request_ctx, conversation=conversation)
                    step_offset += 1
                    checkpoint = take_followup(conn, lease, principal, question_cipher, credential_ref,
                                               step_no=step_offset + 1, step_limit=MAX_UNIFIED_LOOP_STEPS, enforce_token_budget=False)
                    if not checkpoint:
                        raise PlanningFailed("new request checkpoint unavailable")
                else:
                    asked = decision.proposal.user_questions if decision.tool_id == ASK else None
                    if asked:
                        keys = [ref for q in asked.questions for ref in q["candidate_refs"] if ref.startswith("Q")]
                        if keys:
                            if len(asked.questions) != 1 or asked.questions[0]["multi_select"] or len(keys) < 2:
                                raise PlanningFailed("invalid task selector")
                            choices = {key: conversation.task_index()[key].call_id for key in keys}
                            picker = PendingQuestion.start(question, execution.received_at, lease.task_id, asked,
                                                           business_tool="task_choice")
                            return OfficeNoticeOutcome(asked.render(), credential_ref, template=PRIVATE_NOTICE,
                                                       pending_question=replace(picker, task_choices=choices)), None
                    if decision.kind == "REPLY" and decision.reply and not card_source:
                        return ConversationReplyOutcome(
                            ReplyContent(decision.reply, emphasis=True), credential_ref,
                            template=PRIVATE_NOTICE, dialogue_relation=decision.dialogue_relation,
                        ), None
                    if decision.review:
                        if not claim_pending(conn, lease, execution, cipher, previous):
                            return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                                       ok=False, template=PRIVATE_NOTICE), None
                        goal_controller.record_review(conn, lease, step_offset + 1)
                        return OfficeNoticeOutcome(saved_reply(memory) or "已核对之前的写入结果，原请求已完成。", credential_ref,
                                                   template=PRIVATE_NOTICE), None
                    if decision.reason == "DONE" or decision.reason.startswith("DONE "):
                        explicit = decision.reason.split(None, 1)[1].strip() if " " in decision.reason else None
                        resolved = _resolved_selection_outcome(principal, memory, credential_ref, caps, explicit_ref=explicit)
                        if resolved is None:
                            raise PlanningFailed("no verified selection to finish")
                        if not claim_pending(conn, lease, execution, cipher, previous):
                            return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                                       ok=False, template=PRIVATE_NOTICE), None
                        goal_controller.record_review(conn, lease, step_offset + 1)
                        return resolved, None
                    if not claim_pending(conn, lease, execution, cipher, previous):
                        return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                                   ok=False, template=PRIVATE_NOTICE), None
                    if decision.reason == "CANCEL":
                        return OfficeNoticeOutcome("已取消本次请求。", credential_ref, template=PRIVATE_NOTICE, cancelled=True), None
                    request_ctx = replace(request_ctx, question=json.dumps(
                        previous.context(question, execution.received_at), ensure_ascii=False,
                    ), source_group_id=previous.source_group)
            if fixed_doc:
                proposal = doc_proposal
            elif decision is None:
                if (checkpoint and previous is None and not (card_source or quote or resumed)
                        and caps.calendar_write_enabled and caps.meeting_invite_enabled and caps.form_card_enabled):
                    draft = explicit_meeting_choice(question, None, execution.received_at.astimezone(CALENDAR_ZONE))
                    if draft:
                        # The meeting Gateway revalidates access, looks up the named attendees,
                        # and emits a real selection/confirmation card. No interim AI card.
                        return dispatch(draft)
                if conversation and session.turns:
                    checkpoint = partial(checkpoint, observation_key=conversation.evidence_key)
                if callable(getattr(type(planner), "decide", None)):
                    decision = planner.decide(
                        request_ctx, caps=caps, now=execution.received_at, checkpoint=checkpoint,
                        session=conversation if session and session.turns else None,
                        **({"bound_write": quote} if quote else {}),
                    )
                elif quote:
                    proposal = planner.plan_quoted_write(question, quote, meeting_invite_enabled=caps.meeting_invite_enabled)
                else:
                    proposal = planner.plan_tool(question, now=execution.received_at, **caps.to_planner_kwargs())
            if decision is not None:
                logging.getLogger(__name__).info("private_dialogue_decision", extra=log_fields(
                    "private_dialogue_decision", outcome=decision.kind, tool_id=decision.tool_id,
                    reply_kind=decision.reason if decision.kind == "REPLY" else None,
                ))
                if (decision.kind == "REPLY" and decision.reply and previous is None
                        and not (quote or card_source or resumed)):
                    return ConversationReplyOutcome(
                        ReplyContent(decision.reply, emphasis=True), credential_ref, template=PRIVATE_NOTICE,
                        dialogue_relation=decision.dialogue_relation,
                    ), None
                proposal = decision.proposal
            if proposal is None:
                diagnose(lease, "planning", "no_proposal")
                if getattr(planner, "runtime_turns", False):
                    logging.getLogger(__name__).info("private_decision_unresolved", extra=log_fields(
                        "private_decision_unresolved", outcome="no_action",
                    ))
                    return OfficeNoticeOutcome("暂时没能理解本次请求。可以换一种说法，我再帮你处理。",
                                               credential_ref, ok=False, template=PRIVATE_NOTICE), None
                return ReadResult(ProfileCheck("Unsupported")), None
            if proposal.tool_id == ASK:
                return ask(proposal)
            if proposal.tool_id in UNIFIED_READ_TOOL_IDS or proposal.tool_id in LOCAL_TOOLS:
                return execute_unified_agent_loop(
                    conn, lease, execution, request_ctx, proposal,
                    caps=caps, oauth=oauth, dws_mcp=dws_mcp,
                    calendar_actor=calendar_actor, calendar_pilot=calendar_pilot,
                    todo_pilot=todo_pilot, todo_mcp=todo_mcp,
                    question_cipher=question_cipher, planner=None if fixed_doc else planner,
                    stream=stream, dispatch=dispatch, ask=ask,
                    message_search_outcome_factory=_MessageSearchOutcome,
                    memory=memory, step_offset=step_offset,
                    original_goal=None if fixed_doc else (previous.goal if previous else question),
                    resuming_question=previous is not None,
                    session_doc_count=session.document_count if session else 0, lookup=lookup,
                )
            if proposal.tool_id != SELF_PROFILE_TOOL:
                return dispatch(proposal)
            stream.start_step("核验个人授权状态")
        except DelegationChanged:
            diagnose(lease, "authorization", "credential_revoked")
            return ReadResult(ProfileCheck("CredentialRevoked")), stream
        except PermissionError:
            diagnose(lease, "authorization", "permission_denied")
            return ReadResult(ProfileCheck("PermissionDenied")), None
        except (ModelCallFailed, InvalidToolProposal) as exc:
            if previous and not claim_pending(conn, lease, execution, cipher, previous):
                diagnose(lease, "resume", "already_handled")
                return OfficeNoticeOutcome("该任务已处理或不可用。", credential_ref,
                                           ok=False, template=PRIVATE_NOTICE), None
            fallback_phase = "resume_interrupted" if previous and previous.interruption else (
                "resume_question" if previous else "initial"
            )
            phase = getattr(exc, "phase", fallback_phase)
            reason = getattr(exc, "outcome", "invalid_proposal")
            diagnose(lease, "model" if isinstance(exc, ModelCallFailed) else "planning", reason)
            notice = interruption_notice(
                reason, saved_results=saved_reply(memory), verified_writes=len(memory.write_keys),
            )
            interruption = {"phase": phase, "reason": reason}
            if feedback := getattr(exc, "feedback", None):
                interruption["feedback"] = feedback
            return pause(interruption=interruption, notice=notice)
        except PastMeetingTimeError:
            diagnose(lease, "validation", "past_meeting")
            if previous is not None and claim_pending(conn, lease, execution, cipher, previous):
                current_hm = execution.received_at.astimezone(CALENDAR_ZONE).strftime("%H:%M")
                notice = (
                    f"所选会议时间已过（当前北京时间 {current_hm}），请提供未来的日期和时间：\n\n"
                    + (previous.asked.render() if previous.asked else "")
                )
                return OfficeNoticeOutcome(notice, credential_ref, ok=False, template=PRIVATE_NOTICE,
                                           pending_question=replace(previous, call_id=str(lease.task_id))), None
            return ReadResult(ProfileCheck("Transient")), None
        except PlanningFailed as exc:
            diagnose(lease, "planning", "planning_failed")
            if previous is not None and claim_pending(conn, lease, execution, cipher, previous):
                msg = str(exc)
                detail = msg if msg and len(msg) <= 64 and all(ch.isascii() and ch.isprintable() for ch in msg) else None
                with task_log_context(lease):
                    logging.getLogger(__name__).warning(
                        "resume_planning_failed detail=%s", detail,
                        extra=log_fields("resume_planning_failed", **({"error_detail": detail} if detail else {})),
                    )
                # Reissue the same validated questions without changing their original expiry.
                hint = "请补充具体信息，也可回复“取消”结束当前问题：\n\n"
                if previous.asked is None:
                    hint = "未能恢复任务。请补充具体信息，或回复“取消”结束任务。"
                return OfficeNoticeOutcome(hint + (previous.asked.render() if previous.asked else ""), credential_ref, ok=False, template=PRIVATE_NOTICE,
                                           pending_question=replace(previous, call_id=str(lease.task_id))), None
            return ReadResult(ProfileCheck("Transient")), None
        profile_res = invoke(conn, lease, tool, {}, version=1,
                             admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
        return profile_res, stream
    return invoke(conn, lease, tool, {}, version=1,
                  admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher), None


def discard_expired_questions(conn, tenant, installation):
    with conn.transaction():
        expire_paused_requests(conn, tenant, installation)
        conn.execute("""
            DELETE FROM eureka_secrets.session_turns
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.message_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.calendar_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        discard_expired_pending_questions(conn, tenant, installation)
        conn.execute("""
            DELETE FROM eureka_secrets.agent_goals
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))

        conn.execute("""
            WITH expired AS (
                DELETE FROM eureka_secrets.model_questions q
                WHERE q.tenant_id=%s AND q.installation_id=%s
                  AND (
                    (q.expires_at<=clock_timestamp() AND NOT EXISTS (
                        SELECT 1 FROM tasks t
                        WHERE (t.tenant_id,t.installation_id,t.task_id)=(q.tenant_id,q.installation_id,q.task_id)
                          AND t.status='WAITING_AUTH'
                    ))
                    OR q.expires_at + interval '1 minute' <= clock_timestamp()
                  )
                RETURNING tenant_id, installation_id, task_id
            )
            UPDATE tasks t SET status='EXPIRED' FROM expired e
            WHERE (t.tenant_id,t.installation_id,t.task_id)=(e.tenant_id,e.installation_id,e.task_id)
              AND t.status='WAITING_AUTH'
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
