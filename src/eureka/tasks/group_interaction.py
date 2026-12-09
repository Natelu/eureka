"""Process group requests and bind every handoff to the original employee."""
import hmac
import json
from dataclasses import replace
from uuid import UUID, uuid4

from eureka.agent.group_summary import MAX_EVIDENCE, evidence_time
from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND
from eureka.tasks.group_intent import (
    SENSITIVE, SHANGHAI, GroupRequest, group_attendees_prompt, needs_group_attendee_names,
)
from eureka.tasks.inbox import InboundEvent, _receive
from eureka.tasks.leases import _require_owner, claim, finish_with_reply
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.tools.gateway_group_interaction import read_group_interaction
from eureka.tools.gateway_meeting import resolve_group_meeting_proposal

COMMAND = "group_interaction"
REPLY = "group_interaction_v1"
PRIVATE_NOTICE = "group_private_notice_v1"
HANDOFF = "group_handoff_v1"
CONTINUE_ACTION = "eureka_group_continue"
GROUP_NOTICE = "请在与 Eureka 的单聊中发送「继续处理」。"
GROUP_MEETING_NOTICE = "请在与 Eureka 的单聊中查看会议请求。"
GROUP_HELP = (
    "Eureka 群聊用法\n"
    "• 引用一条文字消息，再 @Eureka 说「总结这条消息」\n"
    "• @Eureka 总结本群今天的讨论\n"
    "• @Eureka 搜本群昨天「上线时间」\n"
    "个人查询和确认操作请在私聊继续。"
)
CONTINUE_UNAVAILABLE = "没有可接续的请求。若有多条待处理请求，请使用私聊卡片或通知里的完整命令。"


class GroupHandoffUnavailable(PermissionError):
    """The request has already been taken or is past its continuation window."""


def parse_public_groups(value):
    if not value:
        return frozenset()
    groups = json.loads(value)
    if not isinstance(groups, list) or any(
        not isinstance(item, str) or not 1 <= len(item) <= 256 or any(c.isspace() for c in item)
        for item in groups
    ):
        raise ValueError("invalid group interaction conversation policy")
    return frozenset(groups)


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
    private = lease.kind == "private"
    if not private and request.group != lease.conversation:
        raise PermissionError("group request does not match its original conversation")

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
    elif request.action == "group_attendees":
        if not private and _queue_group_meeting_in_private(conn, lease, principal, request, cipher):
            return lease.task_id
        if private and _can_resolve_group_meeting(principal, oauth, dws_mcp, calendar_pilot, planner):
            handled, message, credential = _handle_private_group_meeting(
                conn, lease, principal, request, oauth, dws_mcp, calendar_pilot, planner,
                form_card_enabled=form_card_enabled,
            )
            if handled:
                return lease.task_id
        else:
            message, credential = (group_attendees_prompt(request.question) if private else None), None
    elif request.action == "private" or (not private and request.group not in public_groups):
        message, credential = None, None
    else:
        material = read_group_interaction(conn, oauth, dws_mcp, principal, request, private=private)
        if not private and (
            material.status in ("denied", "unconfirmed_quote")
            or (request.action == "quote" and not material.evidence)
            or any(SENSITIVE.search(item.content) for item in material.evidence)
        ):
            message, credential = None, None
        else:
            message, credential = _format_result(request, material, summarizer), material.credential

    with conn.transaction():
        if credential is not None and not oauth.cipher.credential_is_current(conn, principal, credential):
            message = "授权已失效，请在私聊发送 /authorize 后重试。" if private else None
            credential = None
        _finish(conn, lease, principal, cipher, message, credential=credential, handoff=request)
    return lease.task_id


def _queue_group_meeting_in_private(conn, lease, principal, request, cipher):
    # A recent direct conversation lets us move straight to the private meeting workflow.
    with conn.transaction():
        conversation = _private_conversation(conn, principal)
        if conversation is None:
            return False
        event = InboundEvent(lease.tenant, lease.installation, f"group-meeting:{lease.task_id}",
                             lease.actor, conversation, "private", COMMAND)
        _receive(conn, event, cipher=cipher, group_payload=request)
        _finish(conn, lease, principal, cipher, GROUP_MEETING_NOTICE)
    return True


def _can_resolve_group_meeting(principal, oauth, dws_mcp, calendar_pilot, planner) -> bool:
    return bool(
        oauth is not None
        and dws_mcp is not None
        and dws_mcp.allows_group_messages(principal)
        and calendar_pilot is not None
        and principal.actor == calendar_pilot.actor
        and planner is not None
    )


def _handoff_group_calendar_proposal(conn, lease, principal, payload, credential_ref, oauth, calendar_pilot) -> bool:
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if (kind != "private" or command != COMMAND
                or actor != principal.actor or actor != calendar_pilot.actor):
            raise PermissionError("group calendar handoff requires the admitted private requester")
        if not oauth.cipher.credential_is_current(conn, principal, credential_ref):
            return False
        event_key = f"group-cal:{lease.task_id}"
        inserted = conn.execute("""
            INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                     conversation_kind, command)
            VALUES (%s,%s,%s,%s,%s,'private',%s)
            ON CONFLICT DO NOTHING RETURNING event_key
        """, (lease.tenant, lease.installation, event_key, actor, conversation, CALENDAR_COMMAND)).fetchone()
        if inserted is not None:
            child_task_id = uuid4()
            conn.execute("""
                INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status)
                VALUES (%s,%s,%s,%s,'QUEUED')
            """, (lease.tenant, lease.installation, event_key, child_task_id))
            conn.execute("""
                INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id))
            sealed = calendar_pilot.cipher.seal_calendar_request(principal, child_task_id, payload)
            conn.execute("""
                INSERT INTO eureka_secrets.calendar_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (lease.tenant, lease.installation, child_task_id, sealed))
        conn.execute(
            "UPDATE tasks SET status='SUCCEEDED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
            lease.key,
        )
        conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
        conn.execute("""
            DELETE FROM eureka_secrets.group_interaction_payloads
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND part='request'
        """, lease.key)
    return True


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
    if material.status == "denied":
        return "需要有效的个人授权才能读取这些消息，请在私聊发送 /authorize 后重试。"
    if material.status not in ("ok", "no_match", "partial"):
        return "暂时无法核实引用消息，请重新引用或转发文字原文。" if request.action == "quote" else (
            "暂时无法读取本群消息，请稍后重试。"
        )
    evidence = sorted(
        (item for item in material.evidence if item.content.strip()),
        key=lambda item: (item.time is not None, item.time),
    )
    if not evidence:
        return ("本次未在已读取的消息里找到结果，读取范围不完整。"
                if material.status == "partial" else "这段时间未找到可用的文字消息。")
    limited = material.status == "partial" or len(evidence) > (5 if request.action == "search" else MAX_EVIDENCE)
    coverage = ["本次仅覆盖部分消息。"] if limited else []
    if request.action == "search":
        lines = [f"• {evidence_time(item, zone=SHANGHAI)}  {item.content[:240]}" for item in evidence[-5:]]
        return "\n\n".join(["本群消息检索结果", *lines, *coverage])
    evidence = evidence[-MAX_EVIDENCE:]
    try:
        points = summarizer.summarize(evidence)
    except PlanningFailed:
        return "暂时无法生成带出处的总结，请稍后重试。"
    if not points:
        return "这些消息里没有识别到有明确依据的结论、待办或未决问题。"
    sections = []
    referenced = set()
    for section in ("结论", "待办", "未决问题"):
        lines = []
        for point in points:
            if point.section == section:
                referenced.update(point.sources)
                refs = "".join(f"[{number}]" for number in point.sources)
                lines.append(f"• {point.text} {refs}")
        if lines:
            sections.append("\n".join([section, *lines]))
    source_lines = []
    for number in sorted(referenced):
        item = evidence[number - 1]
        snippet = " ".join(item.content.split())[:110]
        source_lines.append(f"[{number}] {evidence_time(item, zone=SHANGHAI)}  {snippet}")
    return "\n\n".join(["本群消息总结", *sections, "\n".join(["出处", *source_lines]), *coverage])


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
        public_data = lease.kind == "group" and handoff is not None and handoff.action in ("quote", "history", "search")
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
            SELECT t.task_id,p.ciphertext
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
        task_id, sealed = rows[0]
        continuation = json.loads(cipher.open_group_payload(principal, task_id, "handoff", sealed))
        if card_token is not None and not hmac.compare_digest(continuation["token"], card_token):
            raise PermissionError("invalid handoff callback token")
        if event.conversation_ref is None:
            return None
        request = GroupRequest.decode(continuation["request"])
        if request.action == "private" and needs_group_attendee_names(request.question):
            request = replace(request, action="group_attendees")
        if request.action == "private":
            queued = _receive(conn, InboundEvent(
                event.tenant_id, event.installation_id, event.event_key,
                event.actor_ref, event.conversation_ref, "private", "model_query",
            ), cipher=cipher, question=request.question)
        else:
            queued = _receive(conn, event, cipher=cipher, group_payload=request)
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
        return text, None if request.action == "group_attendees" else continuation["token"]
    if ((kind, destination) != (origin_kind, actor if kind == "private" else group)
            or sealed is None):
        return None
    reply = json.loads(cipher.open_group_payload(principal, task_id, "reply", sealed))
    if kind == "group" and reply["public_data"] and group not in public_groups:
        return (GROUP_NOTICE, None)
    if credential is not None and (not oauth or not oauth.cipher.credential_is_current(conn, principal, credential)):
        return ("授权已失效，请在私聊发送 /authorize 后重试。" if kind == "private" else GROUP_NOTICE, None)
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
          AND event_key NOT LIKE 'model-%%'
        ORDER BY received_at DESC LIMIT 1
    """, principal.scope).fetchone()
    return row[0] if row else None
