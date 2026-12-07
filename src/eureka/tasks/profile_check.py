"""Run the admitted self-profile check and enqueue a private evidence reply."""
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from eureka.agent.planner import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL,
    CALENDAR_UPDATE_TOOL, TODO_PROPOSE_TOOL, PlanningFailed,
)
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND, TodoListResult
from eureka.tasks.batch_selection import BatchSelectionSpec, stage_batch_selection
from eureka.tasks.calendar_read_reply import stage_calendar_notice, stage_calendar_reply
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.contact_read_reply import stage_contact_reply
from eureka.tasks.group_read_reply import stage_group_reply
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter, DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID,
)
from eureka.tasks.leases import _require_owner, claim, finish_with_reply, profile_subject
from eureka.tasks.todo_read_reply import stage_todo_reply
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL,
    CALENDAR_TODAY_TOOL,
    CONTACT_SEARCH_TOOL,
    GROUP_SEARCH_TOOL,
    SELF_PROFILE_TOOL,
    TODO_LIST_TOOL,
    ReadResult,
    build_calendar_batch_create_spec,
    invoke,
    read_calendar_range,
    read_todo_list,
    read_today_calendar,
    resolve_active_delegated_token,
    resolve_calendar_modification,
    resolve_meeting_proposal,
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
class _ContactReadOutcome:
    result: ContactSearchResult
    credential_ref: UUID = field(repr=False)
    query_name: str = field(repr=False)


@dataclass(frozen=True)
class _GroupReadOutcome:
    result: Resolution = field(repr=False)
    credential_ref: UUID = field(repr=False)
    enabled: bool = True


def process_profile_check(conn, tenant, installation, cipher):
    return _process(conn, tenant, installation, cipher, command="self_profile")


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher, *,
                        oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None,
                        todo_mcp=None, dws_mcp=None, form_card_enabled=False,
                        ai_card_sender=None, ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
                        ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY):
    return _process(conn, tenant, installation, cipher, command="model_query",
                    planner=planner, question_cipher=question_cipher, oauth=oauth,
                    calendar_actor=calendar_actor, calendar_pilot=calendar_pilot, todo_pilot=todo_pilot,
                    todo_mcp=todo_mcp, dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
                    ai_card_sender=ai_card_sender, ai_card_template_id=ai_card_template_id,
                    ai_card_content_key=ai_card_content_key)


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


def _process(conn, tenant, installation, cipher, *, command, planner=None, question_cipher=None,
             oauth=None, calendar_actor=None, calendar_pilot=None, todo_pilot=None, todo_mcp=None,
             dws_mcp=None, form_card_enabled=False, ai_card_sender=None,
             ai_card_template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
             ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=command, seconds=120)
    if lease is None:
        return None
    try:
        result = _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor,
                       calendar_pilot, todo_pilot, todo_mcp, dws_mcp=dws_mcp,
                       form_card_enabled=form_card_enabled, ai_card_sender=ai_card_sender,
                       ai_card_template_id=ai_card_template_id,
                       ai_card_content_key=ai_card_content_key)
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
          ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY):
    tool = SELF_PROFILE_TOOL
    if planner is not None:
        with conn.transaction():
            actor = profile_subject(conn, lease)
            principal = Principal(lease.tenant, lease.installation, actor)
        if oauth is not None:
            try:
                credential_ref, _ = resolve_active_delegated_token(conn, oauth, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked"))
            except AuthorizationUnavailable:
                return ReadResult(ProfileCheck("Transient"))
        else:
            try:
                credential_ref, _ = cipher.active_credential(conn, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked"))
        with conn.transaction():
            try:
                question = question_cipher.take_question(conn, principal, lease.task_id)
            except PermissionError:
                return ReadResult(ProfileCheck("InvalidArgument"))
        if question is None:
            return ReadResult(ProfileCheck("InvalidArgument"))
        stream = AICardStreamReporter(
            ai_card_sender, actor, lease.task_id,
            template_id=ai_card_template_id, content_key=ai_card_content_key,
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
            if not group_search_enabled and is_group_lookup_request(question):
                return _GroupReadOutcome(Resolution("denied"), credential_ref, enabled=False)
            meeting_invite_enabled = calendar_write_enabled and dws_mcp_enabled
            stream.start_step("理解需求")
            proposal = planner.plan_tool(
                question, calendar_enabled=calendar_enabled,
                calendar_write_enabled=calendar_write_enabled,
                todo_read_enabled=todo_read_enabled,
                todo_write_enabled=todo_write_enabled,
                contact_search_enabled=contact_search_enabled,
                group_search_enabled=group_search_enabled,
                meeting_invite_enabled=meeting_invite_enabled,
                form_card_enabled=form_card_enabled,
            )
            if proposal is None:
                stream.fail("未能匹配可执行操作，详情请查看下方帮助说明。", last_outcome="未匹配工具")
                return ReadResult(ProfileCheck("Unsupported"))
            if proposal.tool_id == CALENDAR_TODAY_TOOL:
                if not calendar_enabled:
                    stream.fail("缺少日程读取权限，详情请查看下方提示。", last_outcome="无权限")
                    return CalendarResult("denied"), credential_ref, None
                stream.start_step("查询本人主日历（今天）", previous_outcome="识别为日程查询")
                cal_res = read_today_calendar(conn, oauth, lease, pilot_actor=calendar_actor)
                if cal_res.status in ("ok", "no_match"):
                    outcome = f"共 {len(cal_res.events)} 条日程" if cal_res.events else "今天无日程"
                    stream.complete("日程查询完成，结果见下方回复。", last_outcome=outcome)
                else:
                    stream.fail("未能完成日程查询，详情请查看下方提示。", last_outcome="查询失败")
                return cal_res, credential_ref, None
            if proposal.tool_id == CALENDAR_RANGE_TOOL:
                date_range = (proposal.start_date, proposal.end_date)
                if not calendar_enabled:
                    stream.fail("缺少日程读取权限，详情请查看下方提示。", last_outcome="无权限")
                    return CalendarResult("denied"), credential_ref, date_range
                span = (proposal.start_date.isoformat()
                        if proposal.start_date == proposal.end_date
                        else f"{proposal.start_date.isoformat()} 至 {proposal.end_date.isoformat()}")
                stream.start_step(f"查询本人主日历（{span}）", previous_outcome="识别为日程查询")
                cal_res = read_calendar_range(
                    conn, oauth, lease, proposal.start_date, proposal.end_date,
                    pilot_actor=calendar_actor,
                )
                if cal_res.status in ("ok", "no_match"):
                    outcome = f"共 {len(cal_res.events)} 条日程" if cal_res.events else "该时段无日程"
                    stream.complete("日程查询完成，结果见下方回复。", last_outcome=outcome)
                else:
                    stream.fail("未能完成日程查询，详情请查看下方提示。", last_outcome="查询失败")
                return cal_res, credential_ref, date_range
            if proposal.tool_id == CALENDAR_PROPOSE_TOOL:
                if not calendar_write_enabled or not proposal.calendar_request:
                    stream.fail("缺少日程创建权限，详情请查看下方提示。", last_outcome="无权限")
                    return ReadResult(ProfileCheck("PermissionDenied"))
                if proposal.calendar_attendee_names:
                    if not meeting_invite_enabled:
                        stream.fail("缺少会议邀请权限，详情请查看下方提示。", last_outcome="无权限")
                        return ReadResult(ProfileCheck("PermissionDenied"))
                    kind, content = resolve_meeting_proposal(
                        conn, oauth, lease, proposal.calendar_request, proposal.calendar_attendee_names,
                        pilot_actor=calendar_pilot.actor, dws_mcp=dws_mcp,
                        form_card_enabled=form_card_enabled,
                        on_step=lambda label, prev=None: stream.start_step(label, previous_outcome=prev),
                    )
                    if kind == "proposal":
                        stream.complete("会议信息与忙闲核验已就绪，请在下方卡片确认创建。", last_outcome="已生成草稿")
                        return _WriteHandoff("calendar", content, credential_ref, calendar_pilot)
                    if kind == "batch":
                        stream.complete(
                            "存在多位候选同事，请在下方表单卡片勾选要邀请的参会人。",
                            last_outcome="需用户消歧",
                        )
                        return _BatchHandoff(content, credential_ref, calendar_pilot)
                    stream.fail("未能生成会议确认卡，详情请查看下方提示。", last_outcome="未能匹配完整参会人")
                    return _CalendarNoticeOutcome(content, credential_ref, ok=(kind == "notice"))
                stream.start_step("生成日程确认卡片", previous_outcome="识别为创建单人日程")
                stream.complete("日程草稿已就绪，请在下方卡片确认创建。", last_outcome="已生成草稿")
                return _WriteHandoff("calendar", proposal.calendar_request, credential_ref, calendar_pilot)
            if proposal.tool_id == CALENDAR_BATCH_CREATE_TOOL:
                if not (calendar_write_enabled and form_card_enabled and proposal.calendar_batch_create):
                    stream.fail("缺少批量创建日程权限，详情请查看下方提示。", last_outcome="无权限")
                    return ReadResult(ProfileCheck("PermissionDenied"))
                count = len(proposal.calendar_batch_create)
                stream.start_step(f"生成批量日程选择卡片（{count} 项）", previous_outcome="识别为批量创建日程")
                spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
                stream.complete("批量日程选项已就绪，请在下方表单勾选确认。", last_outcome=f"共 {count} 项")
                return _BatchHandoff(spec, credential_ref, calendar_pilot)
            if proposal.tool_id in (CALENDAR_UPDATE_TOOL, CALENDAR_CANCEL_TOOL):
                if not calendar_write_enabled or not proposal.calendar_modify:
                    stream.fail("缺少日程调整权限，详情请查看下方提示。", last_outcome="无权限")
                    return ReadResult(ProfileCheck("PermissionDenied"))
                action_text = "取消日程" if proposal.tool_id == CALENDAR_CANCEL_TOOL else "修改日程"
                stream.start_step("检索本人主日历中匹配的日程", previous_outcome=f"识别为{action_text}")
                kind, content = resolve_calendar_modification(
                    conn, oauth, lease, proposal.calendar_modify,
                    pilot_actor=calendar_pilot.actor, form_card_enabled=form_card_enabled,
                )
                if kind == "proposal":
                    stream.complete("已匹配到待调整日程，请在下方卡片确认。", last_outcome="命中 1 条")
                    return _WriteHandoff("calendar", content, credential_ref, calendar_pilot)
                if kind == "batch":
                    stream.complete(
                        "已匹配到多条日程，请在下方表单勾选确认。",
                        last_outcome=f"命中 {len(content.items)} 条",
                    )
                    return _BatchHandoff(content, credential_ref, calendar_pilot)
                stream.fail("未能匹配可调整日程，详情请查看下方提示。", last_outcome="未命中可调整日程")
                return _CalendarNoticeOutcome(content, credential_ref, ok=(kind == "notice"))
            if proposal.tool_id == TODO_LIST_TOOL:
                if not todo_read_enabled:
                    stream.fail("缺少待办读取权限，详情请查看下方提示。", last_outcome="无权限")
                    return _TodoReadOutcome(TodoListResult("denied"), credential_ref, proposal.todo_is_done)
                stream.start_step("查询本组织及个人待办", previous_outcome="识别为待办查询")
                todo_res = read_todo_list(
                    conn, oauth, lease, is_done=proposal.todo_is_done,
                    pilot_actor=todo_pilot.actor if todo_pilot else None,
                    todo_mcp=todo_mcp if todo_mcp_enabled else None,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                )
                if todo_res.status in ("ok", "no_match", "partial"):
                    outcome = f"共 {len(todo_res.items)} 条待办" if todo_res.items else "暂无匹配待办"
                    stream.complete("待办查询完成，结果见下方回复。", last_outcome=outcome)
                else:
                    stream.fail("未能完成待办查询，详情请查看下方提示。", last_outcome="查询失败")
                return _TodoReadOutcome(todo_res, credential_ref, proposal.todo_is_done)
            if proposal.tool_id == TODO_PROPOSE_TOOL:
                if not todo_write_enabled or not proposal.todo_subject:
                    stream.fail("缺少待办创建权限，详情请查看下方提示。", last_outcome="无权限")
                    return ReadResult(ProfileCheck("PermissionDenied"))
                stream.start_step("生成待办确认卡片", previous_outcome="识别为创建个人待办")
                stream.complete("待办草稿已就绪，请在下方卡片确认创建。", last_outcome="已生成草稿")
                return _WriteHandoff("todo", proposal.todo_subject, credential_ref, todo_pilot)
            if proposal.tool_id == CONTACT_SEARCH_TOOL:
                query_name = proposal.contact_query or ""
                if not contact_search_enabled or not query_name:
                    stream.fail("缺少通讯录查询权限，详情请查看下方提示。", last_outcome="无权限")
                    return _ContactReadOutcome(ContactSearchResult(Resolution("denied")), credential_ref, query_name)
                stream.start_step(f"查询本组织通讯录：{query_name}", previous_outcome="识别为查找同事")
                contact_res = search_org_contacts(
                    conn, oauth, lease, query_name,
                    dws_mcp=dws_mcp if dws_mcp_enabled else None,
                )
                if contact_res.status in ("resolved", "clarify", "partial", "no_match"):
                    outcome = f"命中 {len(contact_res.candidates)} 人" if contact_res.candidates else "未找到匹配同事"
                    stream.complete("通讯录查找完成，结果见下方回复。", last_outcome=outcome)
                else:
                    stream.fail("未能完成通讯录查找，详情请查看下方提示。", last_outcome="查询失败")
                return _ContactReadOutcome(contact_res, credential_ref, query_name)
            if proposal.tool_id == GROUP_SEARCH_TOOL:
                if not group_search_enabled or not proposal.group_query:
                    stream.fail("缺少找群权限，详情请查看下方提示。", last_outcome="无权限")
                    return ReadResult(ProfileCheck("PermissionDenied"))
                stream.start_step("查询本组织内部群", previous_outcome="识别为查找群聊")
                groups = search_visible_groups(conn, oauth, lease, proposal.group_query,
                                               dws_mcp=dws_mcp, credential_ref=credential_ref)
                if groups.status in {"denied", "unavailable"}:
                    stream.fail("未能完成群聊查找，详情请查看下方提示。", last_outcome="查询失败")
                else:
                    outcome = "查询结果不完整" if groups.status == "partial" else "查询完成"
                    stream.complete("群聊查找完成，结果见下方回复。", last_outcome=outcome)
                return _GroupReadOutcome(groups, credential_ref)
            tool = proposal.tool_id
            stream.start_step("核验个人授权状态", previous_outcome="识别为授权核验")
        except PlanningFailed:
            stream.fail("理解请求时出现异常，请稍后重试。", last_outcome="解析失败")
            return ReadResult(ProfileCheck("Transient"))
        profile_res = invoke(conn, lease, tool, {}, version=1,
                             admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
        if profile_res.check.status == "OK":
            stream.complete("授权状态核验完成，结果见下方回复。", last_outcome="授权有效")
        else:
            stream.fail("授权核验未通过，详情请查看下方提示。", last_outcome=profile_res.check.status)
        return profile_res
    return invoke(conn, lease, tool, {}, version=1,
                  admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)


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
