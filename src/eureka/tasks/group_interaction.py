"""Process group requests and bind every handoff to the original employee."""
import hmac
import json
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from eureka.identity.admission import actor_admitted
from eureka.agent.group_summary import MAX_EVIDENCE, SUMMARY_SECTIONS
from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.group_intent import (
    MAX_GROUP_HISTORY_DAYS, SHANGHAI, GroupDateWindowError, GroupRequest, GroupRouteDecision,
    contains_hard_pii, resolve_date_window,
)
from eureka.tasks.group_read_reply import format_group_detail_reply
from eureka.tasks.inbox import InboundEvent, _receive
from eureka.tasks.leases import _require_owner, claim, finish_with_reply
from eureka.tasks.quoted_write import BOUND_WRITE_ACTIONS, QUOTE_WRITE_ACTIONS, QuotedWrite
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.tools.gateway_group_interaction import read_group_interaction
from eureka.tools.gateway_groups import GroupDetailOutcome
from eureka.tools.gateway_meeting import resolve_group_meeting_proposal

ALL_PUBLIC_GROUPS = "*"

COMMAND = "group_interaction"
REPLY = "group_interaction_v1"
PRIVATE_NOTICE = "group_private_notice_v1"
HANDOFF = "group_handoff_v1"
CONTINUE_ACTION = "eureka_group_continue"
GROUP_NOTICE = "请在与 Eureka 的单聊中发送「继续处理」。"
GROUP_MEETING_NOTICE = "请在与 Eureka 的单聊中查看会议请求。"
GROUP_TODO_NOTICE = "请在与 Eureka 的单聊中查看待办请求。"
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
MEETING_DETAILS_REQUIRED = "请补充会议主题及起止时间，例如「明天下午 3 点到 4 点，项目评审会」。"
GROUP_DATE_NOTICE = "请提供有效日期，结束日期最晚为今天，并缩短查询范围后重试。"
LEGACY_ATTENDEES_PROMPT = (
    "目前需要明确参会人姓名，才能为这场会议生成确认卡。\n\n"
    "请在当前单聊中发送会议时间、主题和要邀请的同事姓名（多人用顿号分隔），"
    "例如：明天下午3点约张三、李四开交流会。"
)


def _conservative_group_fallback(request: GroupRequest) -> GroupRouteDecision | None:
    """10-line conservative fallback used ONLY when the Layer 2 LLM router is unavailable."""
    has_quote = bool(request.quote or request.message_id)
    if has_quote and "总结" in request.question:
        return GroupRouteDecision("quote")
    return None


class GroupHandoffUnavailable(PermissionError):
    """The request has already been taken or is past its continuation window."""


def _group_is_public(group: str, public_groups) -> bool:
    return bool(public_groups) and (ALL_PUBLIC_GROUPS in public_groups or group in public_groups)


def parse_public_groups(value):
    if value is None or not str(value).strip() or str(value).strip() == ALL_PUBLIC_GROUPS:
        return frozenset({ALL_PUBLIC_GROUPS})
    groups = json.loads(value)
    if not isinstance(groups, list) or any(
        not isinstance(item, str) or not 1 <= len(item) <= 256 or any(c.isspace() for c in item)
        for item in groups
    ):
        raise ValueError("invalid group interaction conversation policy")
    return frozenset(groups) if groups else frozenset({ALL_PUBLIC_GROUPS})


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
    if lease.bot_user_ref is not None:
        request = replace(request, bot_user_ref=lease.bot_user_ref)
    private = lease.kind == "private"
    if not private and request.group != lease.conversation:
        raise PermissionError("group request does not match its original conversation")

    if private and request.action in QUOTE_WRITE_ACTIONS:
        notice = _handoff_quoted_write(conn, lease, principal, request, cipher, oauth, dws_mcp)
        if notice is not None:
            with conn.transaction():
                _finish(conn, lease, principal, cipher, notice)
        return lease.task_id
    if private and request.action == "group_todo":
        if not request.requested_at:
            with conn.transaction():
                _finish(conn, lease, principal, cipher, "这条请求缺少原始发送时间，请回原群重试。")
            return lease.task_id
        context = QuotedWrite("todo", None, datetime.fromisoformat(request.requested_at), source_group=request.group)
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
        # Layer 2 structured routing (when action is 'route', or 'bound_private' resumed in DM)
        if request.action in ("route", "bound_private"):
            has_quote = bool(request.quote or request.message_id)
            decision = None
            if planner is not None:
                try:
                    route_options = {"has_quote": has_quote}
                    if private:
                        route_options["private"] = True
                    decision = planner.route_group_request(request.question, **route_options)
                except GroupDateWindowError:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, GROUP_DATE_NOTICE)
                    return lease.task_id
                except PlanningFailed:
                    decision = None
            if decision is None:
                decision = _conservative_group_fallback(request)
            if decision is None:
                if private and request.action == "bound_private":
                    # Bound current-group DM resume: never drop request.group even if router is busy.
                    request = replace(request, action="search")
                else:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, ROUTER_BUSY)
                    return lease.task_id
            elif decision.intent == "reply_in_group":
                with conn.transaction():
                    _finish(conn, lease, principal, cipher, GROUP_REPLIES[decision.reply_reason or "ambiguous"])
                return lease.task_id
            elif decision.intent == "handoff_private":
                if private:
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, GROUP_REPLIES["ambiguous"])
                    return lease.task_id
                target_action = "bound_private" if decision.handoff_scope == "current_group" else "private"
                if decision.handoff_reason in BOUND_WRITE_ACTIONS:
                    target_action = decision.handoff_reason
                target = replace(request, action=target_action)
                if target_action == "group_todo" and _queue_group_write_in_private(
                    conn, lease, principal, target, cipher, notice=GROUP_TODO_NOTICE,
                ):
                    return lease.task_id
                with conn.transaction():
                    _finish(conn, lease, principal, cipher, None, handoff=target)
                return lease.task_id
            elif decision.intent == "quote":
                request = replace(request, action="quote")
            elif decision.intent == "history":
                start_iso, end_iso = "", ""
                if decision.last_24_hours:
                    end_dt = datetime.now(SHANGHAI)
                    start_iso, end_iso = (end_dt - timedelta(hours=24)).isoformat(), end_dt.isoformat()
                elif decision.start_date is not None or decision.end_date is not None:
                    try:
                        start_dt, end_dt = resolve_date_window(
                            decision.start_date, decision.end_date, max_days=MAX_GROUP_HISTORY_DAYS,
                        )
                    except GroupDateWindowError:
                        with conn.transaction():
                            _finish(conn, lease, principal, cipher, GROUP_DATE_NOTICE)
                        return lease.task_id
                    start_iso, end_iso = start_dt.isoformat(), end_dt.isoformat()
                request = replace(
                    request, action="history", start=start_iso, end=end_iso, last_24_hours=decision.last_24_hours,
                )
            elif decision.intent == "search":
                slots = decision.search_slots
                request = replace(request, action="search", search_slots=slots)
            elif decision.intent == "group_detail":
                request = replace(request, action="group_detail")
            elif decision.intent == "group_meeting":
                if not (decision.calendar_request or request.calendar_request):
                    with conn.transaction():
                        _finish(conn, lease, principal, cipher, MEETING_DETAILS_REQUIRED)
                    return lease.task_id
                request = replace(
                    request,
                    action="group_attendees",
                    calendar_request=decision.calendar_request or request.calendar_request,
                )
            handoff_request = request

        # Layer 3 controlled dispatcher
        if request.action == "group_attendees":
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
                message, credential = (LEGACY_ATTENDEES_PROMPT if private else None), None
        elif not private and not _group_is_public(request.group, public_groups):
            message, credential = None, None
        else:
            if request.action == "search" and slots is None and planner is not None and request.question:
                try:
                    slots = planner.extract_group_search_slots(request.question)
                except (PlanningFailed, GroupDateWindowError):
                    slots = None
                else:
                    handoff_request = replace(request, search_slots=slots)
            read_kwargs = {"private": private}
            if slots is not None:
                read_kwargs["slots"] = slots
            material = read_group_interaction(
                conn, oauth, dws_mcp, principal, request, **read_kwargs,
            )
            if material.status == "authorization_required":
                message, credential, handoff_request = AUTHORIZE_NOTICE, None, None
            else:
                message, credential = _format_result(request, material, summarizer), material.credential
                if not private and contains_hard_pii(message):
                    message, credential = None, None

    with conn.transaction():
        if credential is not None and not oauth.cipher.credential_is_current(conn, principal, credential):
            message = AUTHORIZE_NOTICE
            credential = None
            handoff_request = None
        _finish(conn, lease, principal, cipher, message, credential=credential, handoff=handoff_request)
    return lease.task_id


def _queue_group_write_in_private(conn, lease, principal, request, cipher, *, notice):
    # A recent direct conversation lets us move straight to the private write workflow.
    with conn.transaction():
        conversation = _private_conversation(conn, principal)
        if conversation is None:
            return False
        if request.action == "group_todo":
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
        prefix = "model-group-todo" if quote.text is None else "quoted-write"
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

    base_request_json = request.calendar_request or None
    if not base_request_json:
        try:
            base_request_json = planner.extract_meeting_request(request.question)
        except PlanningFailed:
            return False, "暂时无法解析会议时间和主题，请稍后重试。", credential_ref
    if not base_request_json:
        return (
            False,
            "已收到你在群里发起的全群会议请求，但缺少明确的会议时间或主题。"
            "请在当前单聊补充时间与主题（例如：明天下午3点给该群所有人拉个交流会）。",
            credential_ref,
        )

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
    evidence = sorted(
        (item for item in material.evidence if item.content.strip()),
        key=lambda item: (item.time is not None, item.time),
    )
    if not evidence:
        return ("本次未在已读取的消息里找到结果，读取范围不完整。"
                if material.status == "partial" else "这段时间未找到可用的文字消息。")
    qualifiers = [material.span_label] if material.span_label else []
    if material.status == "partial" or len(evidence) > MAX_EVIDENCE:
        qualifiers.append("部分消息")
    evidence = evidence[-MAX_EVIDENCE:]
    try:
        points = summarizer.summarize(evidence)
    except PlanningFailed:
        return "暂时无法生成总结，请稍后重试。"
    if not points:
        return "这些消息里没有识别到有明确依据的结论、待办或未决问题。"
    sections = []
    for section in SUMMARY_SECTIONS:
        lines = [f"• {point.text}" for point in points if point.section == section]
        if lines:
            sections.append("\n".join([section, *lines]))
    title = "引用消息总结" if request.action == "quote" else "本群消息总结"
    if qualifiers:
        title += f"（{'，'.join(qualifiers)}）"
    return "\n\n".join([title, *sections])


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
        if request.action == "private":
            queued = _receive(conn, InboundEvent(
                event.tenant_id, event.installation_id, event.event_key,
                event.actor_ref, event.conversation_ref, "private", "model_query",
                event.bot_user_ref or request.bot_user_ref,
            ), cipher=cipher, question=request.question, user_action=True)
        else:
            if request.action in BOUND_WRITE_ACTIONS:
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
          AND event_key NOT LIKE 'group-todo:%%'
          AND event_key NOT LIKE 'model-%%'
        ORDER BY received_at DESC LIMIT 1
    """, principal.scope).fetchone()
    return row[0] if row else None
