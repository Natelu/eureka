"""Process one private model query and deliver its read result or proposal."""
import time
from uuid import uuid4

from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID,
)
from eureka.tasks.batch_selection import stage_batch_selection
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_REPLY, stage_calendar_message
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.contact_read_reply import stage_lookup_reply
from eureka.tasks.inbox import InboundEvent, _receive
from eureka.tasks.leases import _require_owner, claim, discard_model_question, profile_subject
from eureka.tasks.model_read_outcomes import ReadOutcome, group_outcome, notice_outcome, profile_outcome
from eureka.tasks.model_tool_executors import BatchHandoff, ToolCapabilities, ToolContext, WriteHandoff, execute_tool
from eureka.tasks.profile_check import finish_profile_reply, read_profile, record_profile_check
from eureka.tasks.quoted_write import decode_question
from eureka.tasks.todo_read_reply import TEMPLATE as TODO_REPLY, stage_todo_message
from eureka.tools.gateway import resolve_active_delegated_token
from eureka.tools.group_tools import is_group_lookup_request
from eureka.workplace.entities import Resolution


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher, *,
                        oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None,
                        todo_mcp=None, dws_mcp=None, form_card_enabled=False,
                        ai_card_sender=None, ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
                        ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command="model_query", seconds=120)
    if lease is None:
        return None
    try:
        result, stream = _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
                               calendar_pilot, todo_pilot, todo_mcp, dws_mcp=dws_mcp,
                               form_card_enabled=form_card_enabled, ai_card_sender=ai_card_sender,
                               ai_card_template_id=ai_card_template_id,
                               ai_card_content_key=ai_card_content_key)
        if isinstance(result, ReadOutcome) and stream is not None and stream.started:
            if _deliver_read_via_ai_card(conn, lease, cipher, result, stream):
                return lease.task_id
        with conn.transaction():
            principal = _requester(conn, lease)
            _stage_result(conn, lease, principal, cipher, result)
    except PermissionError:
        # A replacement worker or disabled installation owns the next transition.
        return None
    return lease.task_id


def _requester(conn, lease):
    return Principal(lease.tenant, lease.installation, profile_subject(conn, lease))


def _stage_result(conn, lease, principal, cipher, result):
    if isinstance(result, WriteHandoff):
        if _handoff_write_proposal(conn, lease, principal, result, cipher):
            return
    elif isinstance(result, BatchHandoff):
        if stage_batch_selection(conn, lease, principal, result.credential_ref,
                                 result.spec, result.pilot.cipher):
            return
    else:
        _finish_read(conn, lease, principal, cipher, result,
                     authorized=result.is_authorized(conn, principal, cipher))
        return
    denied = profile_outcome("CredentialRevoked")
    _finish_read(conn, lease, principal, cipher, denied, authorized=False)


def _deliver_read_via_ai_card(conn, lease, cipher, result: ReadOutcome, stream) -> bool:
    with conn.transaction():
        principal = _requester(conn, lease)
        authorized = result.is_authorized(conn, principal, cipher)
    summary, body = result.render(authorized)
    if not stream.finish_with_result(summary, body, failed=not authorized):
        return False
    with conn.transaction():
        _finish_read(conn, lease, principal, cipher, result, authorized=authorized, via_card=True)
    return True


def _finish_read(conn, lease, principal, cipher, result: ReadOutcome, *, authorized, via_card=False):
    if result.template in PROFILE_REPLIES:
        code = "CredentialRevoked" if result.status == "OK" and not authorized else result.status
        record_profile_check(conn, lease, code)
        if not via_card:
            finish_profile_reply(conn, lease, code, unsupported_as_help=True)
    elif not via_card:
        _, body = result.render(authorized)
        credential = result.credential_ref if authorized else None
        if result.template == CALENDAR_REPLY:
            stage_calendar_message(conn, lease, principal, body, credential, cipher)
        elif result.template == TODO_REPLY:
            stage_todo_message(conn, lease, principal, body, credential, cipher)
        else:
            stage_lookup_reply(conn, lease, principal, body, credential, cipher, template=result.template)
    if via_card:
        _finish_without_reply(conn, lease, "SUCCEEDED" if authorized else "FAILED")
    else:
        discard_model_question(conn, lease)


def _finish_without_reply(conn, lease, status):
    _require_owner(conn, lease)
    conn.execute("UPDATE tasks SET status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                 (status, *lease.key))
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    discard_model_question(conn, lease)


def _handoff_write_proposal(conn, lease, principal, handoff, cipher):
    actor, conversation, kind, command = _require_owner(conn, lease)
    if (kind != "private" or command != "model_query"
            or actor != principal.actor or actor != handoff.pilot.actor):
        raise PermissionError("write proposal handoff requires the admitted private requester")
    if not cipher.credential_is_current(conn, principal, handoff.credential_ref):
        return False
    event_key = f"model-{handoff.kind}:{lease.task_id}"
    if handoff.kind == "calendar":
        event = InboundEvent(
            lease.tenant, lease.installation, event_key, actor, conversation, "private", CALENDAR_COMMAND,
        )
        _receive(conn, event, calendar_request=handoff.payload, cipher=handoff.pilot.cipher)
    else:
        # Todo handoffs can contain serialized updates and deletes as well as new subjects.
        inserted = conn.execute("""
            INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                     conversation_kind, command)
            VALUES (%s,%s,%s,%s,%s,'private',%s)
            ON CONFLICT DO NOTHING RETURNING event_key
        """, (lease.tenant, lease.installation, event_key, actor, conversation, TODO_COMMAND)).fetchone()
        if inserted is not None:
            child_task_id = uuid4()
            conn.execute("""
                INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status)
                VALUES (%s,%s,%s,%s,'QUEUED')
            """, (lease.tenant, lease.installation, event_key, child_task_id))
            conn.execute("""
                INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id))
            sealed = handoff.pilot.cipher.seal_todo_request(principal, child_task_id, handoff.payload)
            conn.execute("""
                INSERT INTO eureka_secrets.todo_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id, sealed))
    _finish_without_reply(conn, lease, "SUCCEEDED")
    return True


def _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
          calendar_pilot=None, todo_pilot=None, todo_mcp=None, *, dws_mcp=None,
          form_card_enabled=False, ai_card_sender=None,
          ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
          ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY):
    if planner is None:
        profile = read_profile(conn, lease, cipher, oauth=oauth)
        return profile_outcome(profile.check.status, profile.credential_ref), None

    with conn.transaction():
        principal = _requester(conn, lease)
    actor = principal.actor
    if oauth is not None:
        try:
            credential_ref, _ = resolve_active_delegated_token(conn, oauth, principal)
        except PermissionError:
            return profile_outcome("CredentialRevoked"), None
        except AuthorizationUnavailable:
            return profile_outcome("Transient"), None
    else:
        try:
            credential_ref, _ = cipher.active_credential(conn, principal)
        except PermissionError:
            return profile_outcome("CredentialRevoked"), None
    with conn.transaction():
        try:
            question = question_cipher.take_question(conn, principal, lease.task_id)
        except PermissionError:
            return profile_outcome("InvalidArgument"), None
    if question is None:
        return profile_outcome("InvalidArgument"), None
    try:
        question, quoted_write = decode_question(question)
    except ValueError:
        return profile_outcome("InvalidArgument"), None
    started_at = time.monotonic()
    stream = AICardStreamReporter(
        ai_card_sender, actor, lease.task_id,
        template_id=ai_card_template_id, content_key=ai_card_content_key,
        started_at=started_at,
    )
    try:
        caps = ToolCapabilities.for_request(
            principal, oauth, calendar_actor=calendar_actor, calendar_pilot=calendar_pilot,
            todo_pilot=todo_pilot, todo_mcp=todo_mcp, dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
        )
        if quoted_write is not None:
            if quoted_write.credential_ref is not None and quoted_write.credential_ref != credential_ref:
                return profile_outcome("CredentialRevoked"), None
            calendar = quoted_write.kind == "calendar"
            enabled = caps.calendar_write_enabled if calendar else caps.todo_write_enabled
            if not enabled:
                return profile_outcome("PermissionDenied"), None
            proposal = planner.plan_quoted_write(question, quoted_write, meeting_invite_enabled=caps.meeting_invite_enabled)
            if proposal is None:
                message = ("请明确会议主题、日期、起止时间和参会范围，再引用原消息发起会议。"
                           if calendar else "请明确要创建的待办事项，再引用原消息重试。")
                template = CALENDAR_REPLY if calendar else TODO_REPLY
                return notice_outcome("error", message, credential_ref, template=template), None
        elif not caps.group_search_enabled and is_group_lookup_request(question):
            return group_outcome(Resolution("denied"), credential_ref, enabled=False), None
        else:
            proposal = planner.plan_tool(question, **caps.to_planner_kwargs())
        if proposal is None:
            return profile_outcome("Unsupported"), None
        ctx = ToolContext(
            conn=conn, lease=lease, credential_ref=credential_ref, cipher=cipher, oauth=oauth,
            stream=stream, caps=caps, calendar_actor=calendar_actor, calendar_pilot=calendar_pilot,
            todo_pilot=todo_pilot, todo_mcp=todo_mcp, dws_mcp=dws_mcp,
            source_group=quoted_write.source_group if quoted_write is not None else None,
        )
        return execute_tool(ctx, proposal)
    except PlanningFailed:
        return profile_outcome("Transient"), None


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
