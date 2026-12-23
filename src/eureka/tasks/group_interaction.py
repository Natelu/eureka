"""Process group requests and bind every handoff to the original employee."""
import hmac
import json
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from eureka.identity.admission import actor_admitted
from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.presentation import attribution_component
from eureka.ops import detail
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.agent_execution import (
    execute_group_agent_loop,
    materialize_group_request,
    normalize_group_decision,
)
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.group_intent import (
    SHANGHAI, GroupDateWindowError, GroupRequest,
)
from eureka.tasks.group_read_reply import format_group_detail_reply
from eureka.tasks.inbox import InboundEvent, _receive
from eureka.tasks.leases import _require_owner, claim, finish_with_reply
from eureka.tasks.quoted_write import BOUND_WRITE_ACTIONS, QUOTE_WRITE_ACTIONS, QuotedWrite
from eureka.tasks.reply_policy import (
    ALL_PUBLIC_GROUPS,
    evaluate_reply_audience,
    group_allows_public_reply as _group_is_public,
    parse_public_groups,
)
from eureka.tasks.request_context import RequestContext
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.tools.gateway_group_interaction import read_group_interaction
from eureka.tools.gateway_groups import GroupDetailOutcome
from eureka.tools.gateway_meeting import resolve_group_meeting_proposal
from eureka.tools.group_message_service import summarize_evidence

COMMAND = "group_interaction"
REPLY = "group_interaction_v1"
PRIVATE_NOTICE = "group_private_notice_v1"
HANDOFF = "group_handoff_v1"
CONTINUE_ACTION = "eureka_group_continue"
GROUP_NOTICE = "请在与 Eureka 的单聊中发送「继续处理」。"
GROUP_MEETING_NOTICE = "请在与 Eureka 的单聊中查看会议请求。"
GROUP_TODO_NOTICE = "请在与 Eureka 的单聊中查看待办请求。"
GROUP_CLARIFY_NOTICE = "请在与 Eureka 的单聊中回复补充信息。"
GROUP_HELP = (
    "Eureka 群聊用法\n"
    "• 引用一条文字消息，再 @Eureka 总结、创建待办或安排会议\n"
    "• @Eureka 总结本群讨论（默认本周，可指定今天、近 24 小时或日期范围）\n"
    "• @Eureka 搜本群关于某主题的内容（默认本周，支持发件人/文件/图片/链接）\n"
    "• @Eureka 查本群有哪些人 / 给群里所有人明天下午3点拉个会\n"
    "• @Eureka 给本群所有人创建待办，周五前核对项目清单\n"
    "个人查询和确认操作请在私聊继续。"
)
CONTINUE_UNAVAILABLE = "没有可接续的请求。若有多条待处理请求，请使用私聊卡片或通知里的完整命令。"
ROUTER_BUSY = "服务暂时繁忙，请稍后重试，或在私聊中直接告诉我。"
AUTHORIZE_NOTICE = "需要有效的个人授权，请在与 Eureka 的单聊发送 /authorize 后重试。"
GROUP_REPLIES = {
    "greeting": "有需要可以再 @Eureka。",
    "unsupported": "我可以搜索本群消息、总结讨论、查看群成员、安排会议或创建待办。",
    "ambiguous": "请告诉我你要查的消息主题、时间，或想做的事。",
    "missing_quote": "请引用要总结的消息，或告诉我需要总结本群哪段时间的讨论。",
}
GROUP_DATE_NOTICE = "请提供有效日期，结束日期最晚为今天，并缩短查询范围后重试。"


class GroupHandoffUnavailable(PermissionError):
    """The request has already been taken or is past its continuation window."""


def _store(conn, principal, task_id, part, payload, cipher, *, credential=None):
    conn.execute("""
        INSERT INTO eureka_secrets.group_interaction_payloads
            (tenant_id,installation_id,task_id,part,ciphertext,credential_ref)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (*principal.scope[:2], task_id, part,
          cipher.seal_group_payload(principal, task_id, part, payload), credential))


def process_group_interaction(conn, tenant, installation, cipher, summarizer, *,
                              oauth=None, dws_mcp=None, public_groups=(),
                              planner=None, calendar_pilot=None, form_card_enabled=False):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=COMMAND, seconds=180)
        if lease is None:
            return None
        principal = Principal(tenant, installation, lease.actor)
        row = conn.execute("""
            UPDATE eureka_secrets.group_interaction_payloads SET dispatched_at=clock_timestamp()
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND part='request'
              AND dispatched_at IS NULL AND expires_at>clock_timestamp()
            RETURNING ciphertext
        """, lease.key).fetchone()
    if row is None:
        with conn.transaction():
            _finish(conn, lease, principal, cipher, "这条请求已过期或已处理，请重新发送。")
        return lease.task_id

    request = GroupRequest.decode(cipher.open_group_payload(principal, lease.task_id, "request", row[0]))
    traced_read = detail.group_reader(detail.for_job(lease), read_group_interaction)
    if lease.bot_user_ref is not None:
        request = replace(request, bot_user_ref=lease.bot_user_ref)
    ctx = RequestContext.from_group(lease, principal, request)
    private = ctx.is_private

    if private and request.action in QUOTE_WRITE_ACTIONS:
        notice = _handoff_quoted_write(conn, lease, principal, request, cipher, oauth, dws_mcp)
        if notice is not None:
            with conn.transaction():
                _finish(conn, lease, principal, cipher, notice)
        return lease.task_id
    incomplete_group_meeting = request.action == "group_attendees" and not request.calendar_request
    if private and (request.action == "group_todo" or incomplete_group_meeting):
        if not request.question:
            with conn.transaction():
                _finish(conn, lease, principal, cipher, CONTINUE_UNAVAILABLE)
            return lease.task_id
        if not request.requested_at:
            with conn.transaction():
                _finish(conn, lease, principal, cipher, "这条请求缺少原始发送时间，请回原群重试。")
            return lease.task_id
        context = QuotedWrite("calendar" if incomplete_group_meeting else "todo", None,
                              datetime.fromisoformat(request.requested_at), source_group=request.group)
        _handoff_model_write(conn, lease, principal, request, cipher, oauth, context)
        return lease.task_id

    handoff_request = request
    slots = request.search_slots

    # Layer 1 deterministic actions & hard guardrails (no LLM call)
    if request.action == "help":
        message, credential = GROUP_HELP, None
    elif request.action == "missing_quote":
        message, credential = "请在本群引用一条文字消息，再 @Eureka 说「总结这条消息」。", None
    elif request.action == "oversize":
        message, credential = "消息较长，请缩短问题后重新发送。", None
    elif request.action == "private_command":
        message, credential = GROUP_NOTICE, None
    elif request.action == "resume_unavailable":
        message, credential = CONTINUE_UNAVAILABLE, None
    elif request.action == "private" or (not private and request.action == "bound_private"):
        message, credential = None, None
    else:
        # Unified Agent Loop for group chat (`route` / `bound_private`) and resumed bound actions
        handled_loop = False
        if request.action in ("route", "bound_private"):
            raw_decision = None
            if planner is not None:
                try:
                    raw_decision = planner.decide(ctx, private_group_resume=private)
                except GroupDateWindowError:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, GROUP_DATE_NOTICE)
                    return lease.task_id
                except PlanningFailed:
                    raw_decision = None
            initial_decision = normalize_group_decision(raw_decision)
            if initial_decision is None:
                with conn.transaction():
                    _finish(conn, lease, principal, cipher, ROUTER_BUSY)
                return lease.task_id

            # Fail-closed audience gate before executing reads in non-public groups.
            if (not private and initial_decision.kind == "CALL_TOOL"
                    and evaluate_reply_audience(ctx, public_groups=public_groups) == "handoff_private"):
                try:
                    handoff_request = materialize_group_request(request, initial_decision.group_route)
                except GroupDateWindowError:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, GROUP_DATE_NOTICE)
                    return lease.task_id
                message, credential = None, None
                handled_loop = True
            else:
                loop_result = execute_group_agent_loop(
                    conn, principal, request, ctx, initial_decision,
                    oauth=oauth, dws_mcp=dws_mcp, planner=planner,
                    read_fn=traced_read, private=private,
                )
                if loop_result.date_window_error:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, GROUP_DATE_NOTICE)
                    return lease.task_id
                terminal = loop_result.terminal_decision
                terminal_route = terminal.group_route if terminal is not None else None
                if terminal is not None and terminal.kind == "CLARIFY" and terminal_route is not None:
                    if terminal_route.intent == "clarify":
                        group_entry = next(iter(loop_result.memory.groups.values()), None)
                        resolved_name = (
                            group_entry[1]
                            if group_entry and group_entry[1] not in ("Current group", "当前群聊")
                            else ""
                        )
                        loop_facts = dict(loop_result.memory.facts) if loop_result.observations else None
                        if private:
                            origin = QuotedWrite(
                                "clarify", None, ctx.received_at or datetime.now(SHANGHAI),
                                source_group=request.group, clarification=terminal_route.clarification,
                                group_name=resolved_name or None, group_facts=loop_facts,
                            )
                            _handoff_model_write(conn, lease, principal, request, cipher, oauth, origin)
                            return lease.task_id
                        if _queue_group_clarify_in_private(
                            conn, lease, principal, request, cipher,
                            clarification=terminal_route.clarification,
                            group_name=resolved_name or None,
                            group_facts=loop_facts,
                        ):
                            return lease.task_id
                        with conn.transaction():
                            _finish(conn, lease, principal, cipher, None, handoff=replace(
                                request, action="clarify", clarification=terminal_route.clarification,
                                group_name=resolved_name, group_facts=loop_facts,
                            ))
                        return lease.task_id
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher,
                                GROUP_REPLIES[terminal_route.reply_reason or "ambiguous"])
                    return lease.task_id
                if terminal is not None and terminal.kind == "HANDOFF_PRIVATE" and terminal_route is not None:
                    if private:
                        with conn.transaction():
                            _finish(conn, lease, principal, cipher, GROUP_REPLIES["ambiguous"])
                        return lease.task_id
                    target_action = "bound_private" if terminal_route.handoff_scope == "current_group" else "private"
                    if terminal_route.handoff_reason in BOUND_WRITE_ACTIONS:
                        target_action = terminal_route.handoff_reason
                    target = replace(request, action=target_action)
                    if target_action == "group_todo" and _queue_group_write_in_private(
                        conn, lease, principal, target, cipher, notice=GROUP_TODO_NOTICE,
                    ):
                        return lease.task_id
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, None, handoff=target)
                    return lease.task_id
                if terminal is not None and terminal.kind == "PROPOSE_WRITE" and terminal_route is not None:
                    request = materialize_group_request(request, terminal_route)
                    handoff_request = request
                elif loop_result.observations:
                    handled_loop = True
                    if any(mat.status == "authorization_required" for _, mat in loop_result.observations):
                        message, credential, handoff_request = AUTHORIZE_NOTICE, None, None
                    elif len(loop_result.observations) == 1:
                        step_req, material = loop_result.observations[0]
                        handoff_request = step_req
                        message, credential = _format_result(step_req, material, summarizer), material.credential
                        if evaluate_reply_audience(ctx, public_groups=public_groups, reply_text=message) == "handoff_private":
                            message, credential = None, None
                    else:
                        sections = []
                        credential = None
                        for step_req, material in loop_result.observations:
                            if material.credential is not None:
                                credential = material.credential
                            rendered = _format_result(step_req, material, summarizer)
                            if rendered and rendered.strip():
                                sections.append(rendered.strip())
                        handoff_request = loop_result.observations[-1][0]
                        message = "\n\n---\n\n".join(sections) if sections else ROUTER_BUSY
                        if evaluate_reply_audience(ctx, public_groups=public_groups, reply_text=message) == "handoff_private":
                            message, credential = None, None
                else:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, ROUTER_BUSY)
                    return lease.task_id

        # Controlled dispatcher for write handoffs and resumed bound reads
        if handled_loop:
            pass
        elif request.action == "group_attendees":
            if not private and _queue_group_write_in_private(
                conn, lease, principal, request, cipher, notice=GROUP_MEETING_NOTICE,
            ):
                return lease.task_id
            if private and _can_resolve_group_meeting(principal, oauth, dws_mcp, calendar_pilot, planner):
                handled, message, credential = _handle_private_group_meeting(
                    conn, lease, principal, request, oauth, dws_mcp, calendar_pilot, planner,
                    form_card_enabled=form_card_enabled,
                )
                if handled:
                    return lease.task_id
            else:
                message, credential = ("当前无法使用群会议功能。" if private else None), None
        elif evaluate_reply_audience(ctx, public_groups=public_groups) == "handoff_private":
            message, credential = None, None
        else:
            read_kwargs = {"private": private}
            if slots is not None:
                read_kwargs["slots"] = slots
            material = traced_read(
                conn, oauth, dws_mcp, principal, request, **read_kwargs,
            )
            if material.status == "authorization_required":
                message, credential, handoff_request = AUTHORIZE_NOTICE, None, None
            else:
                message, credential = _format_result(request, material, summarizer), material.credential
                if evaluate_reply_audience(ctx, public_groups=public_groups, reply_text=message) == "handoff_private":
                    message, credential = None, None

    with conn.transaction():
        if credential is not None and not oauth.cipher.credential_is_current(conn, principal, credential):
            message = AUTHORIZE_NOTICE
            credential = None
            handoff_request = None
        _finish(conn, lease, principal, cipher, message, credential=credential, handoff=handoff_request)
    return lease.task_id


def _queue_group_clarify_in_private(
    conn, lease, principal, request, cipher, *, clarification, group_name=None, group_facts=None,
):
    """Push a group clarification directly into the requester's recent private chat."""
    with conn.transaction():
        conversation = _private_conversation(conn, principal)
        if conversation is None:
            return False
        (received_at,) = conn.execute("""
            SELECT e.received_at FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
            WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s
        """, lease.key).fetchone()
        origin = QuotedWrite(
            "clarify", None, received_at, source_group=request.group,
            clarification=clarification, group_name=group_name, group_facts=group_facts,
        )
        event = InboundEvent(
            lease.tenant, lease.installation, f"group-clarify:{lease.task_id}",
            lease.actor, conversation, "private", "model_query", request.bot_user_ref,
        )
        _receive(conn, event, question=request.question, quoted_write=origin, cipher=cipher)
        _finish(conn, lease, principal, cipher, GROUP_CLARIFY_NOTICE)
    return True


def _queue_group_write_in_private(conn, lease, principal, request, cipher, *, notice):
    # A recent direct conversation lets us move straight to the private write workflow.
    with conn.transaction():
        conversation = _private_conversation(conn, principal)
        if conversation is None:
            return False
        if request.action in ("group_todo", "group_attendees"):
            (received_at,) = conn.execute("""
                SELECT e.received_at FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
                WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s
            """, lease.key).fetchone()
            request = replace(request, requested_at=received_at.isoformat())
        prefix = "group-todo" if request.action == "group_todo" else "group-meeting"
        event = InboundEvent(lease.tenant, lease.installation, f"{prefix}:{lease.task_id}",
                             lease.actor, conversation, "private", COMMAND, request.bot_user_ref)
        _receive(conn, event, cipher=cipher, group_payload=request)
        _finish(conn, lease, principal, cipher, notice)
    return True


def _can_resolve_group_meeting(principal, oauth, dws_mcp, calendar_pilot, planner) -> bool:
    return bool(
        oauth is not None
        and dws_mcp is not None
        and dws_mcp.allows_group_messages(principal)
        and calendar_pilot is not None
        and actor_admitted(principal.actor, calendar_pilot.actor)
        and planner is not None
    )


def _read_quoted_write_material(conn, oauth, dws_mcp, principal, request):
    quoted = replace(request, action="quote")
    if (quoted.quote and quoted.message_id
            and oauth and dws_mcp and dws_mcp.allows_group_messages(principal)):
        # Inline quote text has no trusted send time. A scoped lookup can supply it.
        resolved = read_group_interaction(
            conn, oauth, dws_mcp, principal, replace(quoted, quote=""), private=True,
        )
        if resolved.status in ("authorization_required", "denied"):
            return resolved
        if resolved.status == "ok" and len(resolved.evidence) == 1:
            evidence = replace(resolved.evidence[0], content=quoted.quote)
            return replace(resolved, evidence=(evidence,))
    return read_group_interaction(conn, oauth, dws_mcp, principal, quoted, private=True)


def _handoff_quoted_write(conn, lease, principal, request, cipher, oauth, dws_mcp):
    unreadable = "暂时无法核实引用消息，请回原群重新引用文字消息后重试。"
    if not request.requested_at or (request.quote_group and request.quote_group != request.group):
        return unreadable
    material = _read_quoted_write_material(conn, oauth, dws_mcp, principal, request)
    if material.status == "authorization_required":
        return AUTHORIZE_NOTICE
    if material.status != "ok" or len(material.evidence) != 1:
        return unreadable
    evidence = material.evidence[0]
    text = evidence.content.strip()[:2500]
    if not text:
        return unreadable
    quote = QuotedWrite(
        "todo" if request.action == "quote_todo" else "calendar",
        text, datetime.fromisoformat(request.requested_at), material.credential,
        quoted_at=evidence.time if evidence.time is not None and evidence.time.utcoffset() is not None else None,
        source_group=request.group,
    )
    return _handoff_model_write(conn, lease, principal, request, cipher, oauth, quote)


def _handoff_model_write(conn, lease, principal, request, cipher, oauth, quote):
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if kind != "private" or command != COMMAND or actor != principal.actor:
            raise PermissionError("group write requires its original private continuation")
        if quote.credential_ref is not None and not oauth.cipher.credential_is_current(
            conn, principal, quote.credential_ref,
        ):
            return AUTHORIZE_NOTICE
        prefix = f"model-group-{quote.kind}" if quote.text is None else "quoted-write"
        event = InboundEvent(
            lease.tenant, lease.installation, f"{prefix}:{lease.task_id}",
            actor, conversation, "private", "model_query", request.bot_user_ref,
        )
        _receive(conn, event, question=request.question, quoted_write=quote, cipher=cipher)
        _finish_group_child(conn, lease)
    return None


def _handoff_group_calendar_proposal(conn, lease, principal, payload, credential_ref, oauth, calendar_pilot) -> bool:
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if (kind != "private" or command != COMMAND
                or actor != principal.actor or not actor_admitted(actor, calendar_pilot.actor)):
            raise PermissionError("group calendar handoff requires the admitted private requester")
        if not oauth.cipher.credential_is_current(conn, principal, credential_ref):
            return False
        event = InboundEvent(
            lease.tenant, lease.installation, f"group-cal:{lease.task_id}",
            actor, conversation, "private", CALENDAR_COMMAND,
        )
        _receive(conn, event, calendar_request=payload, cipher=calendar_pilot.cipher)
        _finish_group_child(conn, lease)
    return True


def _finish_group_child(conn, lease):
    conn.execute(
        "UPDATE tasks SET status='SUCCEEDED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
        lease.key,
    )
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    conn.execute("""
        DELETE FROM eureka_secrets.group_interaction_payloads
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND part='request'
    """, lease.key)


def _handle_private_group_meeting(
    conn, lease, principal, request, oauth, dws_mcp, calendar_pilot, planner, *, form_card_enabled=False,
):
    """Resolve the bound group's members in private and hand off to the calendar confirmation card."""
    try:
        credential_ref, _ = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return False, "需要有效的个人授权才能读取群成员并创建会议，请在私聊发送 /authorize 后重试。", None
    except AuthorizationUnavailable:
        return False, "钉钉授权服务暂时不可用，请稍后重试。", None

    base_request_json = request.calendar_request
    kind, content = resolve_group_meeting_proposal(
        conn, oauth, lease, base_request_json,
        conversation_id=request.group,
        pilot_actor=calendar_pilot.actor,
        dws_mcp=dws_mcp,
        form_card_enabled=form_card_enabled,
    )
    if kind == "proposal":
        if _handoff_group_calendar_proposal(
            conn, lease, principal, content, credential_ref, oauth, calendar_pilot,
        ):
            return True, None, None
        return False, "授权已失效，请在私聊发送 /authorize 后重试。", None
    return False, str(content), credential_ref


def _format_result(request, material, summarizer):
    if material.status == "invalid_date_window":
        return GROUP_DATE_NOTICE
    if request.action == "group_detail":
        if material.status == "denied":
            return "当前账号无法读取本群信息与成员，请检查群权限和个人授权。"
        if material.status not in ("ok", "partial") or material.detail is None or material.detail.info is None:
            return "暂时无法查询本群信息与成员，请稍后重试。"
        outcome = GroupDetailOutcome(
            status=material.status,
            group_name=material.detail.info.title,
            info=material.detail.info,
            members=material.detail.members,
            members_complete=material.detail.members_complete,
        )
        return format_group_detail_reply(outcome, authorized=True)
    if material.status == "denied":
        return "当前账号无法读取本群消息，请检查群权限和个人授权。"
    if material.status not in ("ok", "no_match", "partial"):
        return "暂时无法核实引用消息，请重新引用或转发文字原文。" if request.action == "quote" else (
            "暂时无法读取本群消息，请稍后重试。"
        )
    if request.action in ("search", "bound_private"):
        return _format_group_search(material)
    return _format_group_summary(request, material, summarizer)


def _format_group_search(material):
    items = [item for item in material.evidence if item.content.strip()]
    span = f"（{material.span_label}）" if material.span_label else ""
    if not items:
        return (f"本次未在已读取的本群消息{span}里找到结果，读取范围不完整。"
                if material.status == "partial" else f"本群{span}未找到符合条件的消息。")
    notes = []
    if material.used_fallback and material.searched_keywords:
        orig = "、".join(material.searched_keywords)
        notes.append(f"未找到「{orig}」，已按「{material.used_fallback}」扩大搜索。")
    lines = []
    for item in items[:8]:
        when = item.time.astimezone(SHANGHAI).strftime("%m-%d %H:%M ") if item.time else ""
        who = f"{item.sender}：" if item.sender else ""
        lines.append(f"{when}{who}{item.content[:240]}")
    coverage = ["本次仅覆盖部分消息。"] if material.status == "partial" or len(items) > 8 else []
    return "\n\n".join([f"本群消息检索结果{span}", *notes, "\n".join(lines), *coverage])


def _format_group_summary(request, material, summarizer):
    title = "引用消息总结" if request.action == "quote" else "本群消息总结"
    return summarize_evidence(
        material.evidence,
        summarizer=summarizer,
        title=title,
        span_label=material.span_label,
        partial=material.status == "partial",
    )


def _finish(conn, lease, principal, cipher, message, *, credential=None, handoff=None):
    if message is None:
        # The lease owns this group event. Only the original actor gets a private continuation.
        if lease.kind != "group" or handoff is None:
            raise PermissionError("handoff must originate in a group")
        continuation = json.dumps({"request": handoff.encode(),
                                   "token": cipher.group_card_token(principal, lease.task_id)})
        _store(conn, principal, lease.task_id, "handoff", continuation, cipher)
        finish_with_reply(conn, lease, template=PRIVATE_NOTICE)
        conn.execute("""
            INSERT INTO reply_outbox
              (tenant_id,installation_id,task_id,destination_ref,conversation_kind,template)
            VALUES (%s,%s,%s,%s,'private',%s)
        """, (*lease.key, principal.actor, HANDOFF))
    else:
        public_data = lease.kind == "group" and handoff is not None and handoff.action in ("quote", "history", "search", "group_detail")
        reply = json.dumps({"text": message, "public_data": public_data}, ensure_ascii=False)
        _store(conn, principal, lease.task_id, "reply", reply, cipher, credential=credential)
        finish_with_reply(conn, lease, template=REPLY)
    conn.execute("""
        DELETE FROM eureka_secrets.group_interaction_payloads
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND part='request'
    """, lease.key)


def resume_group_request(conn, event, cipher, source_id=None, *, card_token=None):
    """Consume one encrypted handoff and enqueue a private job in the same transaction."""
    principal = Principal(event.tenant_id, event.installation_id, event.actor_ref)
    if event.conversation_kind != "private" or not event.actor_ref:
        raise PermissionError("continuation requires the requesting employee's private chat")
    with conn.transaction():
        if card_token is None:
            previous = _existing_continuation(conn, event)
            if previous is not None:
                return previous

        rows = conn.execute("""
            SELECT t.task_id,p.ciphertext,e.received_at
            FROM eureka_secrets.group_interaction_payloads p
            JOIN tasks t USING (tenant_id,installation_id,task_id)
            JOIN event_inbox e USING (tenant_id,installation_id,event_key)
            JOIN installations i USING (tenant_id,installation_id)
            WHERE p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s
              AND i.active AND e.command=%s AND e.conversation_kind='group'
              AND p.part='handoff' AND p.expires_at>clock_timestamp()
              AND (%s::uuid IS NULL OR p.task_id=%s)
            ORDER BY p.expires_at DESC LIMIT 2 FOR UPDATE OF p
        """, (*principal.scope, COMMAND, source_id, source_id)).fetchall()
        if len(rows) != 1:
            if card_token is not None:
                raise GroupHandoffUnavailable("handoff unavailable")
            previous = _existing_continuation(conn, event)
            if previous is not None:
                return previous
            return _receive(conn, event, cipher=cipher,
                            group_payload=GroupRequest("resume_unavailable", event.conversation_ref))
        task_id, sealed, received_at = rows[0]
        continuation = json.loads(cipher.open_group_payload(principal, task_id, "handoff", sealed))
        if card_token is not None and not hmac.compare_digest(continuation["token"], card_token):
            raise PermissionError("invalid handoff callback token")
        if event.conversation_ref is None:
            return None
        request = GroupRequest.decode(continuation["request"])
        if request.action in ("private", "clarify"):
            origin = (QuotedWrite(
                "clarify", None, received_at, source_group=request.group,
                clarification=request.clarification,
                group_name=request.group_name or None,
                group_facts=request.group_facts,
            ) if request.action == "clarify" else None)
            queued = _receive(conn, InboundEvent(
                event.tenant_id, event.installation_id, event.event_key,
                event.actor_ref, event.conversation_ref, "private", "model_query",
                event.bot_user_ref or request.bot_user_ref,
            ), cipher=cipher, question=request.question, quoted_write=origin, user_action=True)
        else:
            if request.action in BOUND_WRITE_ACTIONS or request.action == "group_attendees":
                request = replace(request, requested_at=received_at.isoformat())
            queued = _receive(conn, event, cipher=cipher, group_payload=request, user_action=True)
        conn.execute("""
            DELETE FROM eureka_secrets.group_interaction_payloads
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND part='handoff'
        """, (*principal.scope[:2], task_id))
        return queued


def _existing_continuation(conn, event, *, check_conversation=True):
    row = conn.execute("""
        SELECT t.task_id,e.actor_ref,e.conversation_ref,e.conversation_kind,e.command
        FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
        WHERE e.tenant_id=%s AND e.installation_id=%s AND e.event_key=%s
    """, (event.tenant_id, event.installation_id, event.event_key)).fetchone()
    if row is None:
        return None
    _, actor, conversation, kind, command = row
    if (actor != event.actor_ref or kind != "private" or command not in (COMMAND, "model_query")
            or (check_conversation and conversation != event.conversation_ref)):
        raise PermissionError("conflicting continuation replay")
    return row[0]


def take_group_delivery(conn, tenant, installation, task_id, kind, destination, template,
                        cipher, oauth, public_groups):
    """Check the persisted audience and current grant immediately before delivery."""
    row = conn.execute("""
        SELECT e.actor_ref,e.conversation_ref,e.conversation_kind,p.ciphertext,p.credential_ref
        FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
        LEFT JOIN eureka_secrets.group_interaction_payloads p
          ON (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND p.part=%s AND p.expires_at>clock_timestamp()
        WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.command=%s
    """, ("handoff" if template == HANDOFF else "reply", tenant, installation, task_id, COMMAND)).fetchone()
    if row is None:
        return None
    actor, group, origin_kind, sealed, credential = row
    if template == PRIVATE_NOTICE:
        return (GROUP_NOTICE, None) if kind == origin_kind == "group" and destination == group else None
    principal = Principal(tenant, installation, actor)
    if template == HANDOFF:
        if origin_kind != "group" or kind != "private" or destination != actor or sealed is None:
            return None
        continuation = json.loads(cipher.open_group_payload(principal, task_id, "handoff", sealed))
        request = GroupRequest.decode(continuation["request"])
        text = f"请在这条私聊继续群里的请求。可发送「继续处理 {task_id}」。"
        # Group meetings reserve the only card for the final calendar confirmation.
        return text, None if request.action in ("group_attendees", "group_todo") else continuation["token"]
    if ((kind, destination) != (origin_kind, actor if kind == "private" else group)
            or sealed is None):
        return None
    reply = json.loads(cipher.open_group_payload(principal, task_id, "reply", sealed))
    if kind == "group" and reply["public_data"] and not _group_is_public(group, public_groups):
        return (GROUP_NOTICE, None)
    if credential is not None and (not oauth or not oauth.cipher.credential_is_current(conn, principal, credential)):
        return (AUTHORIZE_NOTICE, None)
    return (reply["text"], None)


def discard_group_payloads(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.group_interaction_payloads
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))


def group_continue_card(message, *, pending=True):
    contents = [{"type": "markdown", "text": message, "id": "group_resume_message"}]
    if pending:
        contents.append({
            "type": "action", "id": "group_resume_actions", "actions": [
                {"type": "button", "label": {"type": "text", "text": "继续处理", "id": "group_resume_label"},
                 "actionType": "request", "status": "primary", "id": CONTINUE_ACTION,
                 "params": {"action": CONTINUE_ACTION}},
            ],
        })
    contents.append(attribution_component())
    return {
        "config": {"autoLayout": True, "enableForward": False},
        "header": {"title": {"type": "text", "text": "继续处理群聊请求"}},
        "contents": contents,
    }


def group_continue_feedback(status, source_id):
    if status == "private_message_required":
        text = f"请在当前单聊发送「继续处理 {source_id}」，即可接续这条群请求。"
    elif status == "unavailable":
        text = "这条请求已处理或已过期。需要继续时，请在群里重新 @Eureka 发起请求。"
    else:
        text = "已接续，请查看这条私聊里的处理结果。"
    return group_continue_card(text, pending=False)


def parse_group_click(payload):
    if not isinstance(payload, dict):
        return None
    node = payload.get("content", payload.get("value"))
    if isinstance(node, str):
        try:
            node = json.loads(node)
        except ValueError:
            return None
    data = node.get("cardPrivateData", node) if isinstance(node, dict) else None
    if not isinstance(data, dict):
        return None
    params = data.get("params")
    action_ids = data.get("actionIds")
    declared = action_ids if isinstance(action_ids, list) else []
    declared = [*declared, data.get("actionId"), payload.get("actionId")]
    if isinstance(params, dict):
        declared.append(params.get("action"))
    if CONTINUE_ACTION not in declared:
        return None
    if any(action not in (None, CONTINUE_ACTION) for action in declared):
        raise ValueError("conflicting handoff action")
    ref = payload.get("outTrackId") or payload.get("cardBizId")
    actor = payload.get("userId") or payload.get("senderStaffId")
    if (not isinstance(ref, str) or not isinstance(actor, str) or not actor.strip()
            or any(payload.get(key) not in (None, ref) for key in ("outTrackId", "cardBizId"))
            or any(payload.get(key) not in (None, actor) for key in ("userId", "senderStaffId"))):
        raise ValueError("invalid handoff callback identity")
    return UUID(ref), actor


def accept_group_card(conn, binding, source_id, actor, token, cipher):
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        raise PermissionError("invalid handoff callback token")
    principal = Principal(binding.tenant_id, binding.installation_id, actor)
    signed = hmac.compare_digest(cipher.group_card_token(principal, source_id), token)
    with conn.transaction():
        bound = conn.execute("""
            SELECT 1 FROM tasks t
            JOIN event_inbox e USING (tenant_id,installation_id,event_key)
            JOIN installations i USING (tenant_id,installation_id)
            JOIN reply_outbox o USING (tenant_id,installation_id,task_id)
            WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s
                AND e.actor_ref=%s AND e.conversation_kind='group' AND e.command=%s AND i.active
                AND e.received_at > clock_timestamp()-interval '1 day'
                AND o.template=%s AND o.conversation_kind='private' AND o.destination_ref=e.actor_ref
                AND o.delivery_status IN ('SENDING','ACCEPTED','DELIVERED','UNKNOWN')
        """, (*principal.scope[:2], source_id, actor, COMMAND, HANDOFF)).fetchone()
        if bound is None:
            raise PermissionError("invalid private continuation card")
        event = InboundEvent(binding.tenant_id, binding.installation_id, f"group-card:{source_id}",
                             actor, _private_conversation(conn, principal), "private", COMMAND)
        try:
            queued = resume_group_request(conn, event, cipher, source_id, card_token=token)
        except GroupHandoffUnavailable:
            # A signed, actor-bound card still receives feedback after its question is removed.
            # Old random tokens continue to work only while their encrypted request exists.
            if not signed:
                raise
            prior = _existing_continuation(conn, event, check_conversation=False)
            return "already_queued" if prior is not None else "unavailable"
    return "queued" if queued is not None else "private_message_required"


def _private_conversation(conn, principal):
    row = conn.execute("""
        SELECT conversation_ref FROM event_inbox
        WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND conversation_kind='private'
          AND event_key NOT LIKE 'group-card:%%' AND event_key NOT LIKE 'group-meeting:%%'
          AND event_key NOT LIKE 'group-todo:%%' AND event_key NOT LIKE 'group-clarify:%%'
          AND event_key NOT LIKE 'model-%%'
        ORDER BY received_at DESC LIMIT 1
    """, principal.scope).fetchone()
    return row[0] if row else None
