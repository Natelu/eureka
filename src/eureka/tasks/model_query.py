"""Process one private model query and deliver its read result or proposal."""
from dataclasses import dataclass, field
import time
from uuid import UUID, uuid4

from eureka.agent.planner import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL,
    CALENDAR_UPDATE_TOOL, TODO_MANAGE_TOOL, TODO_PROPOSE_TOOL, PlanningFailed,
)
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND, TodoListResult
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID,
)
from eureka.tasks.batch_selection import BatchSelectionSpec, stage_batch_selection
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_REPLY, stage_calendar_message
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.contact_read_reply import stage_lookup_reply
from eureka.tasks.leases import _require_owner, claim, discard_model_question, profile_subject
from eureka.tasks.model_read_outcomes import (
    ReadOutcome, calendar_outcome, contact_outcome, doc_read_outcome, doc_search_outcome,
    group_detail_outcome, group_messages_outcome, group_outcome, message_search_outcome,
    notice_outcome, profile_outcome, todo_outcome, unread_chats_outcome,
)
from eureka.tasks.profile_check import finish_profile_reply, read_profile, record_profile_check
from eureka.tasks.todo_read_reply import TEMPLATE as TODO_REPLY, stage_todo_message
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
    TODO_LIST_TOOL,
    UNREAD_CHATS_TOOL,
    build_calendar_batch_create_spec,
    build_todo_batch_create_spec,
    invoke,
    list_unread_chats,
    read_calendar_range,
    read_group_detail,
    read_group_messages,
    read_my_doc_by_query,
    read_todo_list,
    read_today_calendar,
    resolve_active_delegated_token,
    resolve_calendar_modification,
    resolve_group_meeting_proposal,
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
    if isinstance(result, _WriteHandoff):
        if _handoff_write_proposal(conn, lease, principal, result, cipher):
            return
    elif isinstance(result, _BatchHandoff):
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
            return group_outcome(Resolution("denied"), credential_ref, enabled=False), None
        todo_manage_enabled = todo_write_enabled and dws_mcp_enabled
        meeting_invite_enabled = calendar_write_enabled and dws_mcp_enabled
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
            return profile_outcome("Unsupported"), None
        if proposal.tool_id == CALENDAR_TODAY_TOOL:
            if not calendar_enabled:
                return calendar_outcome(CalendarResult("denied"), credential_ref, None), None
            stream.start_step("查询本人主日历（今天）")
            cal_res = read_today_calendar(conn, oauth, lease, pilot_actor=calendar_actor)
            return calendar_outcome(cal_res, credential_ref, None), stream
        if proposal.tool_id == CALENDAR_RANGE_TOOL:
            date_range = (proposal.start_date, proposal.end_date)
            if not calendar_enabled:
                return calendar_outcome(CalendarResult("denied"), credential_ref, date_range), None
            span = (proposal.start_date.isoformat()
                    if proposal.start_date == proposal.end_date
                    else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
            stream.start_step(f"查询本人主日历（{span}）")
            cal_res = read_calendar_range(
                conn, oauth, lease, proposal.start_date, proposal.end_date,
                pilot_actor=calendar_actor,
            )
            return calendar_outcome(cal_res, credential_ref, date_range), stream
        # Write flows go directly to FormCard / StandardCard without an extra top AI progress card.
        if proposal.tool_id == CALENDAR_PROPOSE_TOOL:
            if not calendar_write_enabled or not proposal.calendar_request:
                return profile_outcome("PermissionDenied"), None
            if proposal.calendar_attendee_group_name:
                if not (meeting_invite_enabled and group_messages_enabled):
                    return profile_outcome("PermissionDenied"), None
                kind, content = resolve_group_meeting_proposal(
                    conn, oauth, lease, proposal.calendar_request,
                    group_name=proposal.calendar_attendee_group_name,
                    extra_attendee_names=proposal.calendar_attendee_names,
                    pilot_actor=calendar_pilot.actor, dws_mcp=dws_mcp,
                    form_card_enabled=form_card_enabled,
                )
                if kind == "proposal":
                    return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
                if kind == "batch":
                    return _BatchHandoff(content, credential_ref, calendar_pilot), None
                return notice_outcome(kind, content, credential_ref, template=CALENDAR_REPLY), None
            if proposal.calendar_attendee_names:
                if not meeting_invite_enabled:
                    return profile_outcome("PermissionDenied"), None
                kind, content = resolve_meeting_proposal(
                    conn, oauth, lease, proposal.calendar_request, proposal.calendar_attendee_names,
                    pilot_actor=calendar_pilot.actor, dws_mcp=dws_mcp,
                    form_card_enabled=form_card_enabled,
                )
                if kind == "proposal":
                    return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
                if kind == "batch":
                    return _BatchHandoff(content, credential_ref, calendar_pilot), None
                return notice_outcome(kind, content, credential_ref, template=CALENDAR_REPLY), None
            return _WriteHandoff("calendar", proposal.calendar_request, credential_ref, calendar_pilot), None
        if proposal.tool_id == CALENDAR_BATCH_CREATE_TOOL:
            if not (calendar_write_enabled and form_card_enabled and proposal.calendar_batch_create):
                return profile_outcome("PermissionDenied"), None
            spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
            return _BatchHandoff(spec, credential_ref, calendar_pilot), None
        if proposal.tool_id in (CALENDAR_UPDATE_TOOL, CALENDAR_CANCEL_TOOL):
            if not calendar_write_enabled or not proposal.calendar_modify:
                return profile_outcome("PermissionDenied"), None
            kind, content = resolve_calendar_modification(
                conn, oauth, lease, proposal.calendar_modify,
                pilot_actor=calendar_pilot.actor, form_card_enabled=form_card_enabled, dws_mcp=dws_mcp,
            )
            if kind == "proposal":
                return _WriteHandoff("calendar", content, credential_ref, calendar_pilot), None
            if kind == "batch":
                return _BatchHandoff(content, credential_ref, calendar_pilot), None
            return notice_outcome(kind, content, credential_ref, template=CALENDAR_REPLY), None
        if proposal.tool_id == TODO_LIST_TOOL:
            if not todo_read_enabled:
                return todo_outcome(TodoListResult("denied"), credential_ref, proposal.todo_is_done), None
            stream.start_step("查询本组织及个人待办")
            todo_res = read_todo_list(
                conn, oauth, lease, is_done=proposal.todo_is_done,
                pilot_actor=todo_pilot.actor if todo_pilot else None,
                todo_mcp=todo_mcp if todo_mcp_enabled else None,
                dws_mcp=dws_mcp if dws_mcp_enabled else None,
            )
            return todo_outcome(todo_res, credential_ref, proposal.todo_is_done), stream
        if proposal.tool_id == TODO_PROPOSE_TOOL:
            if not todo_write_enabled:
                return profile_outcome("PermissionDenied"), None
            if proposal.todo_batch_create:
                if not form_card_enabled:
                    return profile_outcome("PermissionDenied"), None
                spec = build_todo_batch_create_spec(proposal.todo_batch_create)
                return _BatchHandoff(spec, credential_ref, todo_pilot), None
            if not proposal.todo_subject:
                return profile_outcome("PermissionDenied"), None
            return _WriteHandoff("todo", proposal.todo_subject, credential_ref, todo_pilot), None
        if proposal.tool_id == TODO_MANAGE_TOOL:
            if not todo_manage_enabled or not proposal.todo_manage:
                return profile_outcome("PermissionDenied"), None
            kind, content = resolve_todo_modification(
                conn, oauth, lease, proposal.todo_manage,
                pilot_actor=todo_pilot.actor, dws_mcp=dws_mcp,
                form_card_enabled=form_card_enabled,
            )
            if kind == "proposal":
                return _WriteHandoff("todo", content, credential_ref, todo_pilot), None
            if kind == "batch":
                return _BatchHandoff(content, credential_ref, todo_pilot), None
            return notice_outcome(kind, content, credential_ref, template=TODO_REPLY), None
        if proposal.tool_id == CONTACT_SEARCH_TOOL:
            query_name = proposal.contact_query or ""
            if not contact_search_enabled or not query_name:
                return contact_outcome(ContactSearchResult(Resolution("denied")), credential_ref, query_name), None
            stream.start_step(f"查询本组织通讯录：{query_name}")
            contact_res = search_org_contacts(
                conn, oauth, lease, query_name,
                dws_mcp=dws_mcp if dws_mcp_enabled else None,
            )
            return contact_outcome(contact_res, credential_ref, query_name), stream
        if proposal.tool_id == GROUP_SEARCH_TOOL:
            if not group_search_enabled or not proposal.group_query:
                return profile_outcome("PermissionDenied"), None
            stream.start_step("查询本组织内部群")
            groups = search_visible_groups(conn, oauth, lease, proposal.group_query,
                                           dws_mcp=dws_mcp, credential_ref=credential_ref)
            return group_outcome(groups, credential_ref), stream
        if proposal.tool_id == GROUP_DETAIL_TOOL:
            if not group_messages_enabled or not proposal.group_query:
                return profile_outcome("PermissionDenied"), None
            stream.start_step(f"查询群详情与成员：{proposal.group_query}")
            detail = read_group_detail(
                conn, oauth, lease, group_name=proposal.group_query,
                dws_mcp=dws_mcp, credential_ref=credential_ref,
            )
            return group_detail_outcome(detail, credential_ref), stream
        if proposal.tool_id == GROUP_MESSAGES_TOOL:
            if (not group_messages_enabled or not proposal.group_query
                    or proposal.start_date is None or proposal.end_date is None):
                return profile_outcome("PermissionDenied"), None
            span = (proposal.start_date.isoformat()
                    if proposal.start_date == proposal.end_date
                    else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
            stream.start_step(f"读取群历史消息：{proposal.group_query}（{span}）")
            outcome = read_group_messages(
                conn, oauth, lease, proposal.group_query,
                proposal.start_date, proposal.end_date,
                dws_mcp=dws_mcp, credential_ref=credential_ref,
            )
            return group_messages_outcome(outcome, credential_ref), stream
        if proposal.tool_id in (MESSAGE_SEARCH_TOOL, MY_MENTIONS_TOOL):
            mentions_only = proposal.tool_id == MY_MENTIONS_TOOL
            if not group_messages_enabled or (not mentions_only and not proposal.message_keyword):
                return profile_outcome("PermissionDenied"), None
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
            return message_search_outcome(outcome, credential_ref), stream
        if proposal.tool_id == UNREAD_CHATS_TOOL:
            if not group_messages_enabled:
                return profile_outcome("PermissionDenied"), None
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
            return unread_chats_outcome(outcome, credential_ref), stream
        if proposal.tool_id == DOC_SEARCH_TOOL:
            if not doc_search_enabled:
                return profile_outcome("PermissionDenied"), None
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
            return doc_search_outcome(outcome, credential_ref), stream
        if proposal.tool_id == DOC_READ_TOOL:
            if not doc_search_enabled or not proposal.doc_query:
                return profile_outcome("PermissionDenied"), None
            if proposal.doc_content_keyword:
                stream.start_step(f"在文档中检索：「{proposal.doc_content_keyword}」")
            else:
                stream.start_step("读取文档内容")
            outcome = read_my_doc_by_query(
                conn, oauth, lease, proposal.doc_query,
                content_keyword=proposal.doc_content_keyword,
                dws_mcp=dws_mcp, credential_ref=credential_ref,
            )
            return doc_read_outcome(outcome, credential_ref), stream
        tool = proposal.tool_id
        stream.start_step("核验个人授权状态")
    except PlanningFailed:
        return profile_outcome("Transient"), None
    profile_res = invoke(conn, lease, tool, {}, version=1,
                         admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
    return profile_outcome(profile_res.check.status, profile_res.credential_ref), stream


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
