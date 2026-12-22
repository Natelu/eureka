"""Deliver registered Outbox templates under the caller's transaction."""
from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
import json
import os
from typing import TYPE_CHECKING
from uuid import UUID

from psycopg import Connection

from eureka.identity.admission import Admission, actor_admitted
from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import TEMPLATE_AUTHORIZE_TODO_MCP
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.reply import (
    CALENDAR_OUTCOME_REPLIES, CALENDAR_VERIFIED_REPLY, PROFILE_REPLIES, TODO_OUTCOME_REPLIES,
    TODO_VERIFIED_REPLY, RobotReplies,
)
from eureka.tasks.batch_selection import (
    FORM_CARD_TEMPLATE_ID, RESET_TIME_FIELD, TEMPLATE_RESULT as BATCH_RESULT, TEMPLATE_SELECTION as BATCH_SELECTION,
    build_form_card_params, build_form_card_update, is_doc_batch_kind, take_batch_result_entry,
    take_batch_selection_card, expire_undelivered_meeting_selection,
)
from eureka.tasks.calendar_read_reply import MESSAGE_TODO_NOTICE, TEMPLATE as CALENDAR_READ_REPLY, take_calendar_reply
from eureka.tasks.calendar_confirmation import TEMPLATE as CALENDAR_CONFIRMATION
from eureka.tasks.confirmation_card import (
    VERIFIED_CARD_LABELS, ConfirmationMessage, build_resolved_card, lock_result_card, register_confirmation_card,
)
from eureka.tasks.contact_read_reply import TEMPLATE as CONTACT_READ_REPLY, take_contact_reply, take_group_reply
from eureka.tasks.group_interaction import (
    HANDOFF as GROUP_HANDOFF, PRIVATE_NOTICE as GROUP_NOTICE, REPLY as GROUP_REPLY,
    group_continue_card, take_group_delivery,
)
from eureka.tasks.group_read_reply import TEMPLATE as GROUP_READ_REPLY
from eureka.tasks.onboarding_cards import build_help_card, build_welcome_card, sign_onboarding_token
from eureka.tasks.private_confirmation import take_confirmation_entry
from eureka.tasks.question_card import question_card_params, question_result_track
from eureka.tasks.todo_confirmation import TEMPLATE as TODO_CONFIRMATION
from eureka.tasks.todo_read_reply import MCP_TEMPLATE as TODO_MCP_READ_REPLY, TEMPLATE as TODO_READ_REPLY, take_todo_reply


if TYPE_CHECKING:
    from eureka.apps.card_callback import CardCallbackSettings
    from eureka.apps.oauth_callback import OAuthSettings


type DeliveryResult = tuple[str, str | None]
FAILED: DeliveryResult = ("FAILED", None)

_OUTCOMES = {
    "calendar_failed_v1": ("calendar_write", "FAILED"),
    "calendar_unknown_v1": ("calendar_write", "UNKNOWN"),
    "todo_failed_v1": ("todo_write", "FAILED"),
    "todo_unknown_v1": ("todo_write", "UNKNOWN"),
}



@dataclass(frozen=True, repr=False)
class DeliveryContext:
    conn: Connection
    sender: RobotReplies
    tenant: str
    installation: str
    task_id: UUID
    template: str
    kind: str
    destination: str
    invite: Callable[..., DeliveryResult] | None
    todo_mcp_invite: Callable[..., DeliveryResult] | None
    profile_enabled: bool
    calendar_confirmation_cipher: CredentialCipher | None
    calendar_pilot_actor: Admission
    todo_confirmation_cipher: CredentialCipher | None
    todo_pilot_actor: Admission
    todo_mcp_actor: Admission
    dws_mcp_actors: Admission
    oauth: OAuthSettings | None
    calendar_read_actor: Admission
    card_callback: CardCallbackSettings | None
    form_card_enabled: bool
    group_search_actors: Admission
    group_messages_actors: Admission
    doc_search_actors: Admission
    doc_batch_cipher: CredentialCipher | None
    group_cipher: CredentialCipher | None
    public_groups: Collection[str]
    question_card_cipher: CredentialCipher | None = None

    @property
    def principal(self) -> Principal:
        return Principal(self.tenant, self.installation, self.destination)

    @property
    def task_key(self) -> tuple[str, str, UUID]:
        return self.tenant, self.installation, self.task_id


@dataclass(frozen=True, repr=False)
class PendingCard:
    destination: str
    operation_id: UUID
    message: ConfirmationMessage
    callback_url: str
    fallback_send: Callable[[str, str], DeliveryResult]


type DeliveryHandler = Callable[[DeliveryContext], DeliveryResult | PendingCard]


def _read_payload(read, *args, **kwargs):
    # Expired, revoked or unbound payloads cannot be sent.
    try:
        return read(*args, **kwargs)
    except PermissionError:
        return None


def _deliver_help(ctx: DeliveryContext):
    if (ctx.kind == "private" and ctx.card_callback is not None
            and callable(getattr(ctx.sender, "send_confirmation_card", None))):
        row = ctx.conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM personal_grants g
                JOIN eureka_secrets.delegated_tokens d USING (credential_ref)
                WHERE g.tenant_id=%s AND g.installation_id=%s AND g.actor_ref=%s
                  AND g.expires_at>clock_timestamp() AND g.idle_expires_at>clock_timestamp()
            )
        """, ctx.principal.scope).fetchone()
        authorized = bool(row[0]) if row is not None else False
        card_data = build_help_card(ctx.sender, ctx.destination, authorized=authorized)
        token = sign_onboarding_token(
            ctx.card_callback.cipher, ctx.principal.tenant, ctx.principal.installation,
            ctx.destination, ctx.task_id,
        )
        status, receipt = ctx.sender.send_confirmation_card(
            ctx.destination,
            card_biz_id=str(ctx.task_id),
            card_data=card_data,
            callback_url=f"{ctx.card_callback.callback_url}/{token}",
        )
        if status != "FAILED":
            return status, receipt
    return ctx.sender.send_help(ctx.kind, ctx.destination)


def _deliver_group(ctx: DeliveryContext):
    if ctx.group_cipher is None:
        return FAILED
    delivery = _read_payload(take_group_delivery, ctx.conn, *ctx.task_key, ctx.kind, ctx.destination,
                             ctx.template, ctx.group_cipher, ctx.oauth, ctx.public_groups)
    if delivery is None:
        return FAILED
    message, token = delivery
    if token is not None and ctx.card_callback is not None:
        result = ctx.sender.send_confirmation_card(
            ctx.destination, card_biz_id=str(ctx.task_id), card_data=group_continue_card(message),
            callback_url=f"{ctx.card_callback.callback_url}/{token}",
        )
        if result[0] != "FAILED":
            return result
    return ctx.sender.send_group_interaction(ctx.kind, ctx.destination, message)


def _deliver_profile(ctx: DeliveryContext):
    if ctx.profile_enabled:
        return ctx.sender.send_profile_result(ctx.destination, ctx.template)
    return FAILED


def _deliver_revocation(ctx: DeliveryContext):
    bound = ctx.conn.execute("""
        SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.actor_ref=%s
          AND e.command='revoke' AND e.conversation_kind='private' AND t.status='SUCCEEDED'
    """, (*ctx.task_key, ctx.destination)).fetchone()
    return ctx.sender.send_revocation(ctx.destination) if bound is not None else FAILED


def _deliver_invite(ctx: DeliveryContext):
    invite = ctx.invite if ctx.template == "authorize_v1" else ctx.todo_mcp_invite
    if invite is None:
        return FAILED
    return _read_payload(invite, ctx.conn, ctx.principal, ctx.task_id) or FAILED


def _deliver_read(ctx: DeliveryContext, take, method: str, *args, **kwargs):
    message = _read_payload(take, ctx.conn, ctx.principal, ctx.task_id, *args, **kwargs)
    if message is None:
        return FAILED
    if (ctx.form_card_enabled and ctx.question_card_cipher is not None and ctx.kind == "private"
            and len(message.encode()) <= 1200 and callable(getattr(ctx.sender, "update_form_card", None))):
        track = _read_payload(question_result_track, ctx.conn, ctx.principal, ctx.task_id,
                              ctx.question_card_cipher)
        if track is not None:
            try:
                status = ctx.sender.update_form_card(
                    out_track_id=track,
                    card_param_map=build_form_card_update(
                        card_status="submitted", description=message, button_text="查看结果",
                    ),
                )
            except Exception:
                # The update may already have reached DingTalk. Do not send a duplicate.
                return "UNKNOWN", None
            if status != "FAILED":
                return status, None
    return getattr(ctx.sender, method)(ctx.destination, message)


def _deliver_calendar_read(ctx: DeliveryContext):
    if ctx.oauth is None or not (
        ctx.template == MESSAGE_TODO_NOTICE or actor_admitted(ctx.destination, ctx.calendar_read_actor)
        or actor_admitted(ctx.destination, ctx.calendar_pilot_actor)
    ):
        return FAILED
    if ctx.template == MESSAGE_TODO_NOTICE and ctx.form_card_enabled and ctx.question_card_cipher is not None:
        template = os.getenv("EUREKA_RESCHEDULE_TEMPLATE_ID", "").strip()
        params = _read_payload(question_card_params, ctx.conn, ctx.principal, ctx.task_id,
                               ctx.oauth.cipher, ctx.question_card_cipher, reset_button=bool(template))
        if params is not None:
            result = ctx.sender.send_form_card(ctx.destination, out_track_id=params["question_id"],
                                               template_id=template if RESET_TIME_FIELD in params else FORM_CARD_TEMPLATE_ID,
                                               card_param_map=params)
            if result[0] != "FAILED":
                # Consume the fallback text only once native delivery was accepted or became uncertain.
                _read_payload(take_calendar_reply, ctx.conn, ctx.principal, ctx.task_id, ctx.oauth.cipher)
                return result
    return _deliver_read(ctx, take_calendar_reply, "send_calendar_read_result", ctx.oauth.cipher)


def _deliver_todo_read(ctx: DeliveryContext):
    mcp_bound = ctx.template == TODO_MCP_READ_REPLY
    admitted = actor_admitted(ctx.destination, ctx.todo_mcp_actor) or (not mcp_bound and (
        actor_admitted(ctx.destination, ctx.todo_pilot_actor)
        or actor_admitted(ctx.destination, ctx.dws_mcp_actors)
    ))
    if ctx.oauth is None or not admitted:
        return FAILED
    return _deliver_read(ctx, take_todo_reply, "send_todo_read_result", ctx.oauth.cipher,
                         mcp_bound=mcp_bound)


def _deliver_contact_read(ctx: DeliveryContext):
    if ctx.oauth is None or ctx.dws_mcp_actors is None or not actor_admitted(ctx.destination, ctx.dws_mcp_actors):
        return FAILED
    return _deliver_read(ctx, take_contact_reply, "send_contact_read_result", ctx.oauth.cipher)


def _deliver_group_read(ctx: DeliveryContext):
    if ctx.oauth is None:
        return FAILED
    return _deliver_read(ctx, take_group_reply, "send_group_read_result", ctx.oauth.cipher,
                         directory_allowed=actor_admitted(ctx.destination, ctx.group_search_actors),
                         messages_allowed=actor_admitted(ctx.destination, ctx.group_messages_actors),
                         documents_allowed=actor_admitted(ctx.destination, ctx.doc_search_actors),
                         contacts_allowed=actor_admitted(ctx.destination, ctx.dws_mcp_actors))


def _deliver_confirmation(ctx: DeliveryContext):
    if ctx.template == CALENDAR_CONFIRMATION:
        cipher, command = ctx.calendar_confirmation_cipher, "calendar_write"
    else:
        cipher, command = ctx.todo_confirmation_cipher, "todo_write"
    entry = _read_payload(take_confirmation_entry, ctx.conn, ctx.principal, ctx.task_id, cipher,
                          task_command=command)
    if entry is None:
        return FAILED
    operation_id, conversation_ref, plan_hash, raw_message = entry
    message = ConfirmationMessage.from_json(raw_message)
    fallback_send = (ctx.sender.send_calendar_confirmation if ctx.template == CALENDAR_CONFIRMATION
                     else ctx.sender.send_todo_confirmation)
    if message is None:
        return fallback_send(ctx.destination, raw_message)
    if ctx.card_callback is None:
        return fallback_send(ctx.destination, message.to_fallback_text())
    token = register_confirmation_card(
        ctx.conn, ctx.principal, operation_id, conversation_ref, plan_hash, message, ctx.card_callback.cipher,
    )
    return PendingCard(ctx.destination, operation_id, message,
                       f"{ctx.card_callback.callback_url}/{token}", fallback_send)


def _take_batch_payload(ctx: DeliveryContext, take):
    if (ctx.calendar_confirmation_cipher is None and ctx.todo_confirmation_cipher is None
            and ctx.doc_batch_cipher is None):
        return None
    try:
        return _read_payload(
            take, ctx.conn, ctx.principal, ctx.task_id,
            (ctx.calendar_confirmation_cipher if ctx.calendar_pilot_actor is None or
             actor_admitted(ctx.destination, ctx.calendar_pilot_actor) else None),
            todo_cipher=ctx.todo_confirmation_cipher if actor_admitted(ctx.destination, ctx.todo_pilot_actor) else None,
            doc_cipher=ctx.doc_batch_cipher if actor_admitted(ctx.destination, ctx.doc_search_actors) else None,
        )
    except ValueError:
        return None


def _deliver_batch_selection(ctx: DeliveryContext):
    entry = _take_batch_payload(ctx, take_batch_selection_card)
    if entry is None:
        return FAILED
    batch_id, spec = entry
    if is_doc_batch_kind(spec.kind) and (ctx.oauth is None or not actor_admitted(ctx.destination, ctx.doc_search_actors)):
        return FAILED
    if ctx.form_card_enabled and spec.revision:
        update = getattr(ctx.sender, "update_form_card", None)
        status = "FAILED"
        if callable(update):
            try:
                status = update(out_track_id=str(batch_id), card_param_map=build_form_card_params(batch_id, spec))
            except Exception:
                status = "UNKNOWN"
        if status in ("ACCEPTED", "DELIVERED", "UNKNOWN"):
            return status, None
    elif ctx.form_card_enabled:
        result = ctx.sender.send_form_card(
            ctx.destination, out_track_id=str(batch_id), template_id=FORM_CARD_TEMPLATE_ID,
            card_param_map=build_form_card_params(batch_id, spec),
        )
        if result[0] != "FAILED":
            return result
    if spec.kind == "meeting_attendees":
        if not expire_undelivered_meeting_selection(ctx.conn, ctx.task_key, batch_id):
            return FAILED
        prefix = ("选人卡刷新失败，旧选择已失效。" if spec.revision else
                  "新选人卡未送达，旧卡已失效。" if spec.replacement else "选人卡未送达。")
        return ctx.sender.send_batch_result_text(
            ctx.destination, prefix + "请核对姓名或部门后重新发起会议；本轮未创建会议。",
        )
    return ctx.sender.send_batch_result_text(ctx.destination, spec.to_fallback_text())


def _deliver_batch_result(ctx: DeliveryContext):
    entry = _take_batch_payload(ctx, take_batch_result_entry)
    if entry is None:
        return FAILED
    batch_id, kind, summary = entry
    if is_doc_batch_kind(kind):
        if ctx.oauth is None or not actor_admitted(ctx.destination, ctx.doc_search_actors):
            return FAILED
        card_summary = "已完成所选文档读取，结果已发送至下方。"
        body = summary
        try:
            parsed = json.loads(summary)
            if isinstance(parsed, dict) and isinstance(parsed.get("body"), str):
                body = parsed["body"]
                if isinstance(parsed.get("card_summary"), str) and parsed["card_summary"].strip():
                    card_summary = parsed["card_summary"].strip()
        except ValueError:
            pass
        if ctx.form_card_enabled and callable(getattr(ctx.sender, "update_form_card", None)):
            try:
                ctx.sender.update_form_card(
                    out_track_id=str(batch_id),
                    card_param_map=build_form_card_update(
                        card_status="submitted", description=card_summary, button_text="已完成",
                    ),
                )
            except Exception:
                pass
        return ctx.sender.send_group_read_result(ctx.destination, body)
    if ctx.form_card_enabled:
        lines = summary.splitlines()
        first_line = lines[0].rstrip("：:")
        description = (
            "\n".join(lines[:2]) if kind == "meeting_attendees" and first_line.startswith("待建会议：")
            else f"{first_line}。"
        )
        status = ctx.sender.update_form_card(
            out_track_id=str(batch_id),
            card_param_map=build_form_card_update(
                card_status="submitted", description=description, button_text="已完成",
            ),
        )
        if status != "FAILED":
            return status, None
    return ctx.sender.send_batch_result_text(ctx.destination, summary)


def _deliver_calendar_verified(ctx: DeliveryContext):
    verified = ctx.conn.execute("""
        SELECT 1 FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
          AND w.actor_ref=%s AND w.status='VERIFIED' AND t.status='SUCCEEDED'
    """, (*ctx.task_key, ctx.destination)).fetchone()
    if verified is None:
        return FAILED
    return _deliver_write_result(
        ctx, "calendar_write", CALENDAR_VERIFIED_REPLY, ctx.sender.send_calendar_verified,
    )


def _deliver_todo_verified(ctx: DeliveryContext):
    verified = ctx.conn.execute("""
        SELECT 1 FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
        JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        WHERE w.tenant_id=%s AND w.installation_id=%s AND w.task_id=%s
          AND w.actor_ref=%s AND e.actor_ref=w.actor_ref AND e.command='todo_write'
          AND e.conversation_kind='private' AND w.status='VERIFIED' AND t.status='SUCCEEDED'
    """, (*ctx.task_key, ctx.destination)).fetchone()
    if verified is None:
        return FAILED
    return _deliver_write_result(
        ctx, "todo_write", TODO_VERIFIED_REPLY, ctx.sender.send_todo_verified,
    )


def _deliver_write_outcome(ctx: DeliveryContext):
    command, task_status = _OUTCOMES[ctx.template]
    bound = ctx.conn.execute("""
        SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        LEFT JOIN write_operations w USING (tenant_id, installation_id, task_id)
        WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.actor_ref=%s
          AND e.command=%s AND e.conversation_kind='private' AND t.status=%s
          AND ((t.status='FAILED' AND w.dispatch_lease IS NULL)
            OR (t.status='UNKNOWN'
                AND w.status IN ('DISPATCHED','VERIFYING','UNKNOWN') AND w.dispatch_lease IS NOT NULL))
    """, (*ctx.task_key, ctx.destination, command, task_status)).fetchone()
    if bound is None:
        return FAILED
    if command == "calendar_write":
        message, send = CALENDAR_OUTCOME_REPLIES[ctx.template], ctx.sender.send_calendar_outcome
    else:
        message, send = TODO_OUTCOME_REPLIES[ctx.template], ctx.sender.send_todo_outcome
    return _deliver_write_result(ctx, command, message, send, ctx.template)


def _deliver_write_result(ctx: DeliveryContext, command, message, fallback, *args):
    if ctx.card_callback is not None:
        card = _read_payload(lock_result_card, ctx.conn, ctx.principal, ctx.task_id, command, ctx.card_callback.cipher)
        if card is not None:
            operation_id, spec = card
            if message == CALENDAR_VERIFIED_REPLY and spec.tool == "calendar.create" and any(d.startswith("参会人：") for d in spec.details):
                label = "会议日程已创建，已通过钉钉日历回查确认参会人名单。"
            elif message == TODO_VERIFIED_REPLY and (
                exec_line := next((d for d in spec.details if d.startswith("执行人：")), None)
            ):
                executors_display = exec_line.removeprefix("执行人：").strip()
                label = f"已成功为 {executors_display} 创建待办，并通过钉钉待办详情回查确认执行人名单。"
            elif message in (CALENDAR_VERIFIED_REPLY, TODO_VERIFIED_REPLY):
                label = VERIFIED_CARD_LABELS.get(spec.tool, message)
            else:
                label = message
            status = ctx.sender.update_confirmation_card(
                card_biz_id=str(operation_id),
                card_data=build_resolved_card(spec, status_label=label),
            )
            if status != "FAILED":
                return status, None
            if message == CALENDAR_VERIFIED_REPLY and spec.tool in {"calendar.add_attendees", "calendar.remove_attendees"}:
                return ctx.sender.send_calendar_read_result(ctx.destination, label)
    return fallback(ctx.destination, *args)


_CHAT_HANDLERS = {
    "help_v1": _deliver_help,
    GROUP_HANDOFF: _deliver_group,
    GROUP_NOTICE: _deliver_group,
    GROUP_REPLY: _deliver_group,
}

TEMPLATE_HANDLERS: dict[str, DeliveryHandler] = {
    **_CHAT_HANDLERS,
    "revoked_v1": _deliver_revocation,
    **dict.fromkeys(PROFILE_REPLIES, _deliver_profile),
    "authorize_v1": _deliver_invite,
    TEMPLATE_AUTHORIZE_TODO_MCP: _deliver_invite,
    CALENDAR_READ_REPLY: _deliver_calendar_read,
    TODO_READ_REPLY: _deliver_todo_read,
    TODO_MCP_READ_REPLY: _deliver_todo_read,
    MESSAGE_TODO_NOTICE: _deliver_calendar_read,
    CONTACT_READ_REPLY: _deliver_contact_read,
    GROUP_READ_REPLY: _deliver_group_read,
    CALENDAR_CONFIRMATION: _deliver_confirmation,
    TODO_CONFIRMATION: _deliver_confirmation,
    BATCH_SELECTION: _deliver_batch_selection,
    BATCH_RESULT: _deliver_batch_result,
    "calendar_verified_v1": _deliver_calendar_verified,
    "todo_verified_v1": _deliver_todo_verified,
    **dict.fromkeys(_OUTCOMES, _deliver_write_outcome),
}


def dispatch_delivery(ctx: DeliveryContext) -> DeliveryResult | PendingCard:
    handlers = TEMPLATE_HANDLERS if ctx.kind == "private" else _CHAT_HANDLERS
    handler = handlers.get(ctx.template)
    return handler(ctx) if handler is not None else FAILED
