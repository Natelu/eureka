"""Reusable interactive confirmation cards for all private write operations."""
import hashlib
import json
import secrets
from dataclasses import dataclass
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.presentation import attribution_component
from eureka.tasks.inbox import InboundEvent, _receive
from eureka.tasks.private_confirmation import NONCE, store_confirmation_message
from eureka.tasks.write_operations import (
    WriteConfirmation, _grant_current, cancel_write, confirm_write_digest,
)

ACTION_CONFIRM = "eureka_confirm"
ACTION_CANCEL = "eureka_cancel"
ACTION_RESCHEDULE = "eureka_reschedule"
RESCHEDULE_EVENT_PREFIX = "reschedule:"
RESCHEDULE_PAYLOAD_PREFIX = "EUREKA_RESCHEDULE_V1\n"
PAYLOAD_VERSION = 1

STATUS_CONFIRMED = "✅ **已确认**，正在执行并回查结果…"
STATUS_ALREADY_CONFIRMED = "✅ **该操作已确认处理**，无需重复点击。"
STATUS_CANCELLED = "🚫 **已取消**，未执行任何写入操作。"
STATUS_RESCHEDULING = "🕒 **正在调整时间**，请查看下一条空闲时段选择卡片。"
STATUS_EXPIRED = "⌛ **该确认已过期**，如需继续请重新发起请求。"
STATUS_GRANT_REVOKED = "⚠️ **个人授权已失效或已撤销**，未能执行。请发送 `/authorize` 重新授权后再试。"

VERIFIED_CARD_LABELS = {
    "calendar.update": "日程已修改，并通过钉钉日历回查确认。",
    "calendar.add_attendees": "参会人已追加，并通过钉钉日历回查确认。",
    "calendar.remove_attendees": "参会人已移除，并通过钉钉日历回查确认。",
    "calendar.delete": "日程已取消，并通过钉钉日历回查确认。",
    "todo.create": "个人待办已创建，并通过钉钉待办详情回查确认。",
    "todo.complete": "待办已标记完成，并通过钉钉待办详情回查确认。",
    "todo.reopen": "待办已重新标为未完成，并通过钉钉待办详情回查确认。",
    "todo.update": "待办已修改，并通过钉钉待办详情回查确认。",
    "todo.delete": "待办已删除，并通过钉钉待办详情回查确认。",
}


@dataclass(frozen=True)
class ConfirmationCardSpec:
    """Domain-agnostic presentation and binding metadata for any write confirmation."""

    task_command: str
    tool: str
    provider: str
    title: str
    subject: str
    details: tuple[str, ...]
    notice: str
    confirm_command: str
    attention: str | None = None
    reschedule_draft: dict | None = None

    def to_dict(self) -> dict:
        data = {
            "task_command": self.task_command,
            "tool": self.tool,
            "provider": self.provider,
            "title": self.title,
            "subject": self.subject,
            "details": list(self.details),
            "notice": self.notice,
            "confirm_command": self.confirm_command,
        }
        if self.attention:
            data["attention"] = self.attention
        if self.reschedule_draft:
            data["reschedule_draft"] = dict(self.reschedule_draft)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ConfirmationCardSpec":
        if not isinstance(data, dict):
            raise ValueError("invalid confirmation card spec")
        details = data.get("details")
        if not isinstance(details, list) or not all(isinstance(item, str) for item in details):
            raise ValueError("invalid confirmation card details")
        fields = {}
        for key in ("task_command", "tool", "provider", "title", "subject", "notice", "confirm_command"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"invalid confirmation card field: {key}")
            fields[key] = value
        attention = data.get("attention")
        if attention is not None and (not isinstance(attention, str) or not attention.strip()):
            raise ValueError("invalid confirmation card attention")
        reschedule_draft = data.get("reschedule_draft")
        if reschedule_draft is not None and not isinstance(reschedule_draft, dict):
            raise ValueError("invalid confirmation card reschedule_draft")
        return cls(details=tuple(details), attention=attention, reschedule_draft=reschedule_draft, **fields)


@dataclass(frozen=True)
class ConfirmationMessage:
    spec: ConfirmationCardSpec
    operation_id: UUID
    nonce: str

    def to_json(self) -> str:
        return json.dumps({
            "v": PAYLOAD_VERSION,
            "operation_id": str(self.operation_id),
            "nonce": self.nonce,
            "spec": self.spec.to_dict(),
        }, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "ConfirmationMessage | None":
        if not isinstance(raw, str) or not raw.startswith("{"):
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("v") != PAYLOAD_VERSION:
            return None
        nonce = data.get("nonce")
        if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
            return None
        try:
            operation_id = UUID(str(data.get("operation_id")))
            spec = ConfirmationCardSpec.from_dict(data.get("spec"))
        except (ValueError, TypeError):
            return None
        return cls(spec=spec, operation_id=operation_id, nonce=nonce)

    def to_fallback_text(self) -> str:
        lines = [
            f"{self.spec.title}「{self.spec.subject}」",
            *self.spec.details,
            f"{self.spec.notice}请在本私聊回复：",
            f"{self.spec.confirm_command} {self.operation_id} {self.nonce}",
        ]
        if self.spec.attention:
            lines.insert(0, self.spec.attention)
        return "\n".join(lines)


@dataclass(frozen=True)
class ParsedCardCallback:
    corp_id: str | None
    operation_id: UUID
    user_id: str
    action: str  # "confirm" | "cancel"


@dataclass(frozen=True)
class CardClickOutcome:
    status: str
    spec: ConfirmationCardSpec
    task_id: UUID
    operation_id: UUID
    status_label: str


def store_confirmation_card_message(conn, lease, principal, offer, spec: ConfirmationCardSpec,
                                    cipher, *, template: str):
    """Store a structured confirmation message reusable for both interactive cards and text fallback."""
    payload = ConfirmationMessage(spec=spec, operation_id=offer.operation_id, nonce=offer.nonce)
    store_confirmation_message(
        conn, lease, principal, offer, payload.to_json(), cipher,
        task_command=spec.task_command, template=template,
    )


def _body_markdown(spec: ConfirmationCardSpec, *, footer: str) -> str:
    parts = [f"**{spec.subject}**"]
    if spec.attention:
        parts.insert(0, f"**{spec.attention}**")
    if spec.details:
        parts.append("\n".join(f"- {line}" for line in spec.details))
    parts.append(footer)
    return "\n\n".join(parts)


def build_pending_card(spec: ConfirmationCardSpec) -> dict:
    """Build a DingTalk StandardCard JSON payload with Confirm/Cancel (and Reschedule on conflict)."""
    can_reschedule = bool(spec.attention and spec.reschedule_draft)
    confirm_label = "强行确认" if can_reschedule else "确认执行"
    actions = [
        {
            "type": "button",
            "label": {
                "type": "text",
                "text": confirm_label,
                "id": "label_confirm",
            },
            "actionType": "request",
            "status": "primary",
            "id": ACTION_CONFIRM,
            "params": {"action": "confirm"},
        },
    ]
    if can_reschedule:
        actions.append({
            "type": "button",
            "label": {
                "type": "text",
                "text": "换时间",
                "id": "label_reschedule",
            },
            "actionType": "request",
            "status": "normal",
            "id": ACTION_RESCHEDULE,
            "params": {"action": "reschedule"},
        })
    actions.append({
        "type": "button",
        "label": {
            "type": "text",
            "text": "取消",
            "id": "label_cancel",
        },
        "actionType": "request",
        "status": "normal",
        "id": ACTION_CANCEL,
        "params": {"action": "cancel"},
    })
    return {
        "config": {
            "autoLayout": True,
            "enableForward": False,
        },
        "header": {
            "title": {
                "type": "text",
                "text": spec.title,
            },
        },
        "contents": [
            {
                "type": "markdown",
                "text": _body_markdown(spec, footer=spec.notice),
                "id": "markdown_body",
            },
            {
                "type": "divider",
                "id": "divider_actions",
            },
            {
                "type": "action",
                "actions": actions,
                **({"actionOrientation": "HORIZONTAL"} if can_reschedule else {}),
                "id": "action_confirm_cancel",
            },
            attribution_component(),
        ],
    }


def build_resolved_card(spec: ConfirmationCardSpec, *, status_label: str, include_details: bool = True,
                        header_title: str = "操作状态") -> dict:
    """Build a button-free StandardCard showing the final confirmation or cancellation status."""
    return {
        "config": {
            "autoLayout": True,
            "enableForward": False,
        },
        "header": {
            "title": {
                "type": "text",
                "text": header_title if include_details else "Eureka 操作状态",
            },
        },
        "contents": [
            {
                "type": "markdown",
                "text": (_body_markdown(spec, footer=status_label) if include_details
                         else status_label),
                "id": "markdown_body",
            },
            attribution_component(),
        ],
    }


def parse_dingtalk_card_callback(payload: dict) -> ParsedCardCallback:
    """Parse and normalize a DingTalk interactive card button callback body."""
    if not isinstance(payload, dict):
        raise ValueError("card callback body must be a JSON object")
    corp_id = payload.get("corpId")
    if corp_id is not None and (not isinstance(corp_id, str) or not corp_id.strip()):
        raise ValueError("invalid corpId")
    out_track = payload.get("outTrackId")
    card_biz = payload.get("cardBizId")
    if out_track is not None and card_biz is not None and out_track != card_biz:
        raise ValueError("conflicting card identifiers")
    raw_id = out_track if out_track is not None else card_biz
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise ValueError("missing card identifier")
    try:
        operation_id = UUID(raw_id.strip())
    except ValueError:
        raise ValueError("invalid card identifier") from None
    user_id = payload.get("userId") or payload.get("senderStaffId")
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("missing callback userId")
    content = payload.get("content")
    if content is None:
        content = payload.get("value")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            raise ValueError("invalid callback content JSON") from None
    if not isinstance(content, dict):
        raise ValueError("missing callback content")
    private_data = content.get("cardPrivateData")
    if not isinstance(private_data, dict):
        private_data = content
    action_ids = private_data.get("actionIds")
    single_action_id = private_data.get("actionId") or payload.get("actionId")
    params = private_data.get("params")
    actions = set()
    if isinstance(action_ids, list):
        for item in action_ids:
            if item == ACTION_CONFIRM:
                actions.add("confirm")
            elif item == ACTION_CANCEL:
                actions.add("cancel")
            elif item == ACTION_RESCHEDULE:
                actions.add("reschedule")
    if isinstance(single_action_id, str):
        if single_action_id == ACTION_CONFIRM:
            actions.add("confirm")
        elif single_action_id == ACTION_CANCEL:
            actions.add("cancel")
        elif single_action_id == ACTION_RESCHEDULE:
            actions.add("reschedule")
    if isinstance(params, dict):
        param_action = params.get("action")
        if param_action in ("confirm", ACTION_CONFIRM):
            actions.add("confirm")
        elif param_action in ("cancel", ACTION_CANCEL):
            actions.add("cancel")
        elif param_action in ("reschedule", ACTION_RESCHEDULE):
            actions.add("reschedule")
    if len(actions) != 1:
        raise ValueError("missing or ambiguous card action")
    return ParsedCardCallback(
        corp_id=corp_id.strip() if corp_id is not None else None,
        operation_id=operation_id,
        user_id=user_id.strip(),
        action=next(iter(actions)),
    )


def _seal_card_context(card_cipher, principal: Principal, operation_id: UUID, *,
                       plan_hash: bytes, conversation_ref: str, spec: ConfirmationCardSpec,
                       nonce: str | None) -> bytes:
    body = {
        "v": PAYLOAD_VERSION,
        "operation_id": str(operation_id),
        "plan_hash": bytes(plan_hash).hex(),
        "conversation_ref": conversation_ref,
        "spec": spec.to_dict(),
    }
    if nonce is not None:
        body["nonce"] = nonce
    return card_cipher.seal_confirmation_card(
        principal, operation_id, json.dumps(body, ensure_ascii=False, separators=(",", ":")),
    )


def register_confirmation_card(conn, principal: Principal, operation_id: UUID,
                               conversation_ref: str, plan_hash: bytes,
                               message: ConfirmationMessage, card_cipher) -> str:
    """Persist an encrypted card callback binding and return its opaque one-card URL token."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).digest()
    sealed = _seal_card_context(
        card_cipher, principal, operation_id,
        plan_hash=plan_hash, conversation_ref=conversation_ref,
        spec=message.spec, nonce=message.nonce,
    )
    conn.execute("""
        INSERT INTO eureka_secrets.confirmation_cards
            (operation_id, callback_token_hash, sealed_context, expires_at)
        VALUES (%s, %s, %s, clock_timestamp() + interval '10 minutes')
        ON CONFLICT (operation_id) DO UPDATE SET
            callback_token_hash=excluded.callback_token_hash,
            sealed_context=excluded.sealed_context,
            expires_at=excluded.expires_at
    """, (operation_id, token_hash, sealed))
    return token


def delete_confirmation_card(conn, operation_id: UUID) -> None:
    conn.execute("DELETE FROM eureka_secrets.confirmation_cards WHERE operation_id=%s", (operation_id,))


def _open_card_context(card_cipher, principal, operation_id, sealed_context, conversation_ref, plan_hash):
    raw = card_cipher.open_confirmation_card(principal, operation_id, sealed_context)
    try:
        ctx = json.loads(raw)
        spec = ConfirmationCardSpec.from_dict(ctx["spec"])
        ctx_hash = bytes.fromhex(ctx["plan_hash"])
    except (ValueError, KeyError, TypeError):
        raise PermissionError("corrupted confirmation card context") from None
    if (ctx.get("operation_id") != str(operation_id)
            or ctx.get("conversation_ref") != conversation_ref
            or ctx_hash != bytes(plan_hash)):
        raise PermissionError("confirmation card binding mismatch")
    return spec, ctx.get("nonce")


def lock_result_card(conn, principal: Principal, task_id: UUID, command: str, card_cipher):
    """Find the original recipient's card and serialize its update with callback refreshes."""
    row = conn.execute("""
        SELECT w.operation_id, w.credential_ref, c.sealed_context, w.conversation_ref, w.plan_hash
        FROM write_operations w JOIN eureka_secrets.confirmation_cards c USING (operation_id)
        WHERE w.tenant_id=%s AND w.installation_id=%s AND w.actor_ref=%s AND w.task_id=%s
          AND c.expires_at > clock_timestamp()
        FOR UPDATE OF c
    """, (*principal.scope, task_id)).fetchone()
    if row is None or not _grant_current(conn, principal, row[1]):
        return None
    operation_id, _, *context = row
    spec, _ = _open_card_context(card_cipher, principal, operation_id, *context)
    if spec.task_command != command:
        raise PermissionError("confirmation card command mismatch")
    return operation_id, spec


def _resolved_label_for_status(status: str) -> str:
    if status == "CANCELLED":
        return STATUS_CANCELLED
    if status == "EXPIRED":
        return STATUS_EXPIRED
    return STATUS_ALREADY_CONFIRMED


def handle_card_click(conn, binding, token: str, callback: ParsedCardCallback, card_cipher, *,
                      model_cipher=None) -> CardClickOutcome:
    """Authenticate and atomically process a Confirm, Reschedule, or Cancel button click."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("card callback must own its transaction")
    if not isinstance(token, str) or not NONCE.fullmatch(token):
        raise PermissionError("invalid card callback token")
    if callback.corp_id is not None and callback.corp_id != binding.tenant_id:
        raise PermissionError("card callback tenant differs from installation binding")
    token_hash = hashlib.sha256(token.encode()).digest()
    with conn.transaction():
        row = conn.execute("""
            SELECT w.operation_id, w.task_id, w.actor_ref, w.conversation_ref,
                   w.credential_ref, w.plan_hash, w.status, w.expires_at <= clock_timestamp(),
                   c.sealed_context, i.active
            FROM eureka_secrets.confirmation_cards c
            JOIN write_operations w USING (operation_id)
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN installations i USING (tenant_id, installation_id)
            WHERE c.callback_token_hash=%s
              AND w.tenant_id=%s AND w.installation_id=%s
              AND c.expires_at > clock_timestamp()
            FOR UPDATE OF w, t, c
        """, (token_hash, binding.tenant_id, binding.installation_id)).fetchone()
        if row is None:
            raise PermissionError("unknown or expired card callback token")
        (operation_id, task_id, actor_ref, conversation_ref, credential_ref,
         plan_hash, status, is_expired, sealed_context, active) = row
        if not active or operation_id != callback.operation_id or actor_ref != callback.user_id:
            raise PermissionError("card callback actor or operation mismatch")
        principal = Principal(binding.tenant_id, binding.installation_id, actor_ref)
        spec, nonce = _open_card_context(
            card_cipher, principal, operation_id, sealed_context, conversation_ref, plan_hash,
        )

        if status != "WAITING":
            return CardClickOutcome(
                status=f"already_{status.lower()}",
                spec=spec, task_id=task_id, operation_id=operation_id,
                status_label=_resolved_label_for_status(status),
            )

        scrubbed = _seal_card_context(
            card_cipher, principal, operation_id,
            plan_hash=bytes(plan_hash), conversation_ref=conversation_ref,
            spec=spec, nonce=None,
        )
        if is_expired:
            conn.execute("UPDATE write_operations SET status='EXPIRED' WHERE operation_id=%s", (operation_id,))
            conn.execute(
                "UPDATE tasks SET status='EXPIRED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                (binding.tenant_id, binding.installation_id, task_id),
            )
            conn.execute("DELETE FROM eureka_secrets.write_plans WHERE operation_id=%s", (operation_id,))
            conn.execute("DELETE FROM eureka_secrets.calendar_confirmation_messages WHERE operation_id=%s",
                         (operation_id,))
            conn.execute("UPDATE eureka_secrets.confirmation_cards SET sealed_context=%s WHERE operation_id=%s",
                         (scrubbed, operation_id))
            return CardClickOutcome(
                status="expired", spec=spec, task_id=task_id,
                operation_id=operation_id, status_label=STATUS_EXPIRED,
            )

        if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
            return CardClickOutcome(
                status="already_processed", spec=spec, task_id=task_id,
                operation_id=operation_id, status_label=STATUS_ALREADY_CONFIRMED,
            )

        if callback.action == "cancel":
            if not cancel_write(conn, principal, conversation_ref, WriteConfirmation(operation_id, nonce)):
                return CardClickOutcome(
                    status="already_processed", spec=spec, task_id=task_id,
                    operation_id=operation_id, status_label=STATUS_ALREADY_CONFIRMED,
                )
            conn.execute("UPDATE eureka_secrets.confirmation_cards SET sealed_context=%s WHERE operation_id=%s",
                         (scrubbed, operation_id))
            return CardClickOutcome(
                status="cancelled", spec=spec, task_id=task_id,
                operation_id=operation_id, status_label=STATUS_CANCELLED,
            )

        if callback.action == "reschedule":
            if not spec.reschedule_draft:
                raise PermissionError("reschedule not enabled for this card")
            if not _grant_current(conn, principal, credential_ref):
                return CardClickOutcome(
                    status="grant_revoked", spec=spec, task_id=task_id,
                    operation_id=operation_id, status_label=STATUS_GRANT_REVOKED,
                )
            if model_cipher is None:
                raise PermissionError("reschedule model key unavailable")
            if not cancel_write(conn, principal, conversation_ref, WriteConfirmation(operation_id, nonce)):
                return CardClickOutcome(
                    status="already_processed", spec=spec, task_id=task_id,
                    operation_id=operation_id, status_label=STATUS_ALREADY_CONFIRMED,
                )
            conn.execute("UPDATE eureka_secrets.confirmation_cards SET sealed_context=%s WHERE operation_id=%s",
                         (scrubbed, operation_id))
            payload_text = RESCHEDULE_PAYLOAD_PREFIX + json.dumps(
                spec.reschedule_draft, ensure_ascii=False, separators=(",", ":"),
            )
            _receive(
                conn,
                InboundEvent(
                    binding.tenant_id, binding.installation_id,
                    RESCHEDULE_EVENT_PREFIX + str(operation_id),
                    actor_ref, conversation_ref, "private", "model_query",
                ),
                question=payload_text,
                cipher=model_cipher,
                user_action=True,
            )
            return CardClickOutcome(
                status="rescheduled", spec=spec, task_id=task_id,
                operation_id=operation_id, status_label=STATUS_RESCHEDULING,
            )

        if not _grant_current(conn, principal, credential_ref):
            return CardClickOutcome(
                status="grant_revoked", spec=spec, task_id=task_id,
                operation_id=operation_id, status_label=STATUS_GRANT_REVOKED,
            )
        if not confirm_write_digest(
            conn, principal, conversation_ref, bytes(plan_hash), WriteConfirmation(operation_id, nonce),
        ):
            return CardClickOutcome(
                status="already_processed", spec=spec, task_id=task_id,
                operation_id=operation_id, status_label=STATUS_ALREADY_CONFIRMED,
            )
        conn.execute("UPDATE eureka_secrets.confirmation_cards SET sealed_context=%s WHERE operation_id=%s",
                     (scrubbed, operation_id))
        return CardClickOutcome(
            status="confirmed", spec=spec, task_id=task_id,
            operation_id=operation_id, status_label=STATUS_CONFIRMED,
        )
