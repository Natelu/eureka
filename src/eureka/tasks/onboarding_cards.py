"""Interactive Welcome Card and /help Card (DingTalk StandardCard) with signed quick-action callbacks."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hmac
import json
import re
from time import time
from uuid import UUID

from eureka.identity.admission import actor_admitted, valid_employee
from eureka.tasks import memory_clear
from eureka.tasks.inbox import InboundEvent, receive

AI_SIGNATURE = "由 AI 代发"
ONBOARDING_ACTION_PREFIX = "eureka_onboarding_"
ONBOARDING_TOKEN_PREFIX = "ob1"
ONBOARDING_EXP_LEN = 8   # 32-bit unix timestamp as 8 lowercase hex chars
ONBOARDING_MAC_LEN = 24  # 12-byte HMAC-SHA256 as 24 lowercase hex chars
ONBOARDING_TOKEN_TTL_SECONDS = 24 * 3600

ACTION_START_AUTHORIZE = "start_authorize"
ACTION_OPEN_HELP = "open_help"
ACTION_TRY_CALENDAR = "try_calendar"
ACTION_TRY_TODOS = "try_todos"
ACTION_CLEAR_MEMORY = "clear_memory"

ALLOWED_ACTIONS = frozenset({
    ACTION_START_AUTHORIZE,
    ACTION_OPEN_HELP,
    ACTION_TRY_CALENDAR,
    ACTION_TRY_TODOS,
    ACTION_CLEAR_MEMORY,
})

_GREETING_STRIP = re.compile(r"[\s，,。\.！!？\?~～、；;：:]+")
_ONBOARDING_GREETINGS = frozenset({
    "你好", "您好", "嗨", "哈喽", "在吗", "在不在", "hi", "hello", "hey",
    "你是谁", "你是做什么的", "你是干什么的", "你是干嘛的",
    "你能干什么", "你可以干什么", "你能做什么", "你可以做什么", "你能帮我做什么", "你能帮我干什么",
    "你有什么功能", "有什么功能", "都有什么功能", "功能介绍", "怎么用", "怎么使用", "如何使用",
    "介绍一下你自己", "自我介绍", "开始使用", "欢迎", "/welcome",
})


def is_onboarding_greeting(text: str | None) -> bool:
    """Return True only for short pure greetings or capability-intro questions (never business requests)."""
    if not isinstance(text, str):
        return False
    cleaned = _GREETING_STRIP.sub("", text).casefold()
    if not cleaned or len(cleaned) > 20:
        return False
    return cleaned in _ONBOARDING_GREETINGS


def _card_capabilities(sender, actor: str) -> tuple[str, ...]:
    """Build ultra-concise capability bullets strictly from the employee's admitted permissions."""
    nl_ready = bool(
        getattr(sender, "authorization_enabled", False)
        and getattr(sender, "profile_enabled", False)
        and getattr(sender, "model_enabled", False)
    )
    if not nl_ready:
        return ()
    sections: list[str] = []
    can_cal_read = actor_admitted(actor, getattr(sender, "calendar_read_actor", None))
    can_cal_write = actor_admitted(actor, getattr(sender, "calendar_write_actor", None))
    can_contact = actor_admitted(actor, getattr(sender, "contact_search_actors", ()))
    if can_cal_read or can_cal_write:
        items = []
        if can_cal_read:
            items.append("查日程/视频会议")
        if can_cal_write:
            items.append("约会/改删日程" if can_contact else "建/改/删日程")
        sections.append(f"📅 **日程**：{'、'.join(items)}")

    can_todo_read = actor_admitted(actor, getattr(sender, "todo_read_actors", ()))
    can_todo_write = actor_admitted(actor, getattr(sender, "todo_write_actor", None))
    if can_todo_read or can_todo_write:
        items = ["查待办"]
        if can_todo_write:
            items.append("建/派/管待办" if can_contact else "建/管待办")
        sections.append(f"✅ **待办**：{'、'.join(items)}")

    can_group_search = actor_admitted(actor, getattr(sender, "group_search_actors", ()))
    can_group_msgs = actor_admitted(actor, getattr(sender, "group_messages_actors", ()))
    if can_contact or can_group_search or can_group_msgs:
        items = []
        if can_contact:
            items.append("找同事")
        if can_group_search:
            items.append("找群")
        if can_group_msgs:
            items.append("搜消息/总结群/查@我")
        sections.append(f"💬 **群聊与人**：{'、'.join(items)}")

    if actor_admitted(actor, getattr(sender, "doc_search_actors", ())):
        sections.append("📄 **文档**：搜/读钉钉文档与文件夹")
    return tuple(sections)


def _action_button(action: str, label: str, *, primary: bool = False, welcome: bool = False) -> dict:
    return {
        "type": "button",
        "label": {
            "type": "text",
            "text": label,
            "id": f"label_{action}",
        },
        "actionType": "request",
        "status": "primary" if primary else "normal",
        "id": f"{ONBOARDING_ACTION_PREFIX}{action}",
        "params": {
            "onboarding_action": action,
            "card_kind": "welcome" if welcome else "help",
        },
    }


def build_welcome_card(sender, actor: str) -> dict:
    """Build a compact 3-second DingTalk StandardCard for first-time / unauthenticated users."""
    body_lines = [
        "直接说人话就能帮你查日程与视频会议、管待办、搜群消息、读文档。",
        "🔒 仅按个人权限读取，新增/修改均先弹确认卡再执行。",
        "",
        "点击下方完成个人授权（5 分钟内有效）即可开始使用。",
        "",
        AI_SIGNATURE,
    ]
    return {
        "config": {
            "autoLayout": True,
            "enableForward": False,
        },
        "header": {
            "title": {
                "type": "text",
                "text": "👋 欢迎使用 Eureka 个人办公助手",
            },
        },
        "contents": [
            {
                "type": "markdown",
                "text": "\n".join(body_lines),
                "id": "markdown_welcome",
            },
            {
                "type": "divider",
                "id": "divider_welcome_actions",
            },
            {
                "type": "action",
                "actions": [
                    _action_button(ACTION_START_AUTHORIZE, "🔐 开启个人授权", primary=True, welcome=True),
                    _action_button(ACTION_OPEN_HELP, "📖 使用指南", welcome=True),
                ],
                "actionOrientation": "HORIZONTAL",
                "id": "actions_welcome",
            },
        ],
    }


def build_help_card(sender, actor: str, *, authorized: bool) -> dict:
    """Build a short, scannable DingTalk StandardCard for /help with quick-start buttons."""
    caps = _card_capabilities(sender, actor)
    nl_ready = bool(
        getattr(sender, "authorization_enabled", False)
        and getattr(sender, "profile_enabled", False)
        and getattr(sender, "model_enabled", False)
    )
    can_cal = nl_ready and actor_admitted(actor, getattr(sender, "calendar_read_actor", None))
    can_todo = nl_ready and (
        actor_admitted(actor, getattr(sender, "todo_read_actors", ()))
        or actor_admitted(actor, getattr(sender, "todo_write_actor", None))
    )

    lines: list[str] = []
    if caps:
        lines.append("**直接说话就能办**")
        lines.extend(f"- {line}" for line in caps)
    lines.append("")
    lines.append(AI_SIGNATURE)

    buttons: list[dict] = []
    if not authorized and getattr(sender, "authorization_enabled", False):
        buttons.append(_action_button(ACTION_START_AUTHORIZE, "🔐 开启个人授权", primary=True))
    else:
        if can_cal:
            buttons.append(_action_button(ACTION_TRY_CALENDAR, "📅 查今天日程", primary=True))
        if can_todo:
            buttons.append(_action_button(ACTION_TRY_TODOS, "✅ 查未完成待办", primary=not buttons))
        if nl_ready and len(buttons) < 3:
            buttons.append(_action_button(ACTION_CLEAR_MEMORY, "🧹 重置对话"))

    contents: list[dict] = [
        {
            "type": "markdown",
            "text": "\n".join(lines),
            "id": "markdown_help",
        },
    ]
    if buttons:
        contents.extend([
            {
                "type": "divider",
                "id": "divider_help_actions",
            },
            {
                "type": "action",
                "actions": buttons[:3],
                "actionOrientation": "HORIZONTAL",
                "id": "actions_help",
            },
        ])
    return {
        "config": {
            "autoLayout": True,
            "enableForward": False,
        },
        "header": {
            "title": {
                "type": "text",
                "text": "Eureka 个人办公助手",
            },
        },
        "contents": contents,
    }


def build_welcome_auth_sent_card() -> dict:
    """In-place update after the user clicks '开启个人授权'."""
    return {
        "config": {
            "autoLayout": True,
            "enableForward": False,
        },
        "header": {
            "title": {
                "type": "text",
                "text": "Eureka 个人办公助手",
            },
        },
        "contents": [
            {
                "type": "markdown",
                "text": "\n\n".join([
                    "✅ **已发送个人授权链接**，请在下方私聊消息中点击完成授权（5 分钟内有效）。",
                    AI_SIGNATURE,
                ]),
                "id": "markdown_welcome",
            },
        ],
    }


def _mac_input(tenant_id: str, installation_id: str, actor: str, card_id: UUID, exp_hex: str) -> bytes:
    return f"{tenant_id}|{installation_id}|{actor}|{card_id.hex}|{exp_hex}".encode("utf-8")


def sign_onboarding_token(cipher, tenant_id: str, installation_id: str, actor: str,
                          card_id: UUID, *, now: int | None = None) -> str:
    """Create a 35-char URL-safe HMAC token bound to (tenant, installation, actor, card_id, exp)."""
    exp = int(time() if now is None else now) + ONBOARDING_TOKEN_TTL_SECONDS
    exp_hex = f"{exp:08x}"
    mac = cipher.onboarding_card_mac(_mac_input(tenant_id, installation_id, actor, card_id, exp_hex))[:ONBOARDING_MAC_LEN]
    return f"{ONBOARDING_TOKEN_PREFIX}{exp_hex}{mac}"


@dataclass(frozen=True)
class OnboardingToken:
    tenant_id: str
    installation_id: str
    actor: str
    card_id: UUID
    expires_at: int


def verify_onboarding_token(cipher, token: str, *, tenant_id: str, installation_id: str,
                            actor: str, card_id: UUID, now: int | None = None) -> OnboardingToken | None:
    """Verify a 35-char onboarding callback token against the exact callback actor and card_id."""
    if not isinstance(token, str) or not token.startswith(ONBOARDING_TOKEN_PREFIX):
        return None
    rest = token[len(ONBOARDING_TOKEN_PREFIX):]
    if len(rest) != ONBOARDING_EXP_LEN + ONBOARDING_MAC_LEN:
        raise PermissionError("malformed onboarding token")
    exp_hex, mac = rest[:ONBOARDING_EXP_LEN], rest[ONBOARDING_EXP_LEN:]
    try:
        exp = int(exp_hex, 16)
    except ValueError:
        raise PermissionError("invalid onboarding token expiry") from None
    if not valid_employee(actor):
        raise PermissionError("invalid onboarding actor")
    expected = cipher.onboarding_card_mac(_mac_input(tenant_id, installation_id, actor, card_id, exp_hex))[:ONBOARDING_MAC_LEN]
    if not hmac.compare_digest(mac, expected):
        raise PermissionError("invalid onboarding token signature")
    current = int(time() if now is None else now)
    if exp <= current:
        raise PermissionError("onboarding token expired")
    return OnboardingToken(tenant_id, installation_id, actor, card_id, exp)


@dataclass(frozen=True)
class ParsedOnboardingClick:
    corp_id: str | None
    card_biz_id: UUID
    user_id: str
    action: str
    card_kind: str
    open_conversation_id: str | None = None


def parse_onboarding_click(payload: dict) -> ParsedOnboardingClick | None:
    """Extract an onboarding/help quick-action click from a DingTalk StandardCard callback payload."""
    if not isinstance(payload, dict):
        return None
    raw_content = payload.get("content") if "content" in payload else payload.get("value")
    if isinstance(raw_content, str):
        try:
            content = json.loads(raw_content)
        except ValueError:
            return None
    elif isinstance(raw_content, dict):
        content = raw_content
    else:
        return None
    if not isinstance(content, dict):
        return None
    private_data = content.get("cardPrivateData")
    if not isinstance(private_data, dict):
        private_data = content
    params = private_data.get("params") if isinstance(private_data.get("params"), dict) else {}

    action = params.get("onboarding_action")
    if action is None:
        # DingTalk StandardCard may report only actionIds / actionId on request buttons.
        candidates: list[str] = []
        action_ids = private_data.get("actionIds")
        if isinstance(action_ids, list):
            candidates.extend(item for item in action_ids if isinstance(item, str))
        single_id = private_data.get("actionId") or payload.get("actionId")
        if isinstance(single_id, str):
            candidates.append(single_id)
        for item in candidates:
            if item.startswith(ONBOARDING_ACTION_PREFIX):
                action = item[len(ONBOARDING_ACTION_PREFIX):]
                break
    if action is None:
        return None
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        raise ValueError("unsupported onboarding action")

    card_kind = params.get("card_kind") if params.get("card_kind") in ("welcome", "help") else (
        "welcome" if action in (ACTION_START_AUTHORIZE, ACTION_OPEN_HELP) else "help"
    )
    user_id = payload.get("userId") or payload.get("senderStaffId")
    if not valid_employee(user_id):
        raise ValueError("missing callback userId")
    raw_biz_id = payload.get("outTrackId") or payload.get("cardBizId")
    try:
        card_biz_id = UUID(str(raw_biz_id).strip())
    except (ValueError, TypeError):
        raise ValueError("invalid onboarding cardBizId") from None
    corp_id = payload.get("corpId")
    if corp_id is not None and not isinstance(corp_id, str):
        raise ValueError("invalid corpId")
    open_conv = payload.get("openConversationId")
    open_conversation_id = open_conv.strip() if isinstance(open_conv, str) and open_conv.strip() else None
    return ParsedOnboardingClick(corp_id, card_biz_id, user_id, action, card_kind, open_conversation_id)


def onboarding_quick_action(event_key: str | None) -> str | None:
    """Return the whitelisted onboarding action for an onboarding:<uuid>:<action>[:<bucket>] key."""
    if not isinstance(event_key, str) or not event_key.startswith("onboarding:"):
        return None
    parts = event_key.split(":")
    if len(parts) not in (3, 4):
        return None
    try:
        UUID(parts[1])
    except ValueError:
        return None
    action = parts[2]
    if action not in ALLOWED_ACTIONS:
        return None
    if len(parts) == 4 and not parts[3].isdigit():
        return None
    return action


def _resolve_card_conversation(conn, tenant_id: str, installation_id: str,
                               actor: str, card_id: UUID,
                               open_conversation_id: str | None = None) -> str:
    """Resolve the original private openConversationId for a help/welcome card without leaving conn in-transaction."""
    if isinstance(open_conversation_id, str) and open_conversation_id.strip():
        return open_conversation_id.strip()
    tx = getattr(conn, "transaction", None)
    if not callable(tx):
        return actor
    try:
        with tx():
            row = conn.execute("""
                SELECT e.conversation_ref
                FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s
                  AND e.actor_ref=%s AND e.conversation_kind='private'
                LIMIT 1
            """, (tenant_id, installation_id, card_id, actor)).fetchone()
    except Exception:
        return actor
    if isinstance(row, (tuple, list)) and row and isinstance(row[0], str) and row[0].strip():
        return row[0].strip()
    return actor


def handle_onboarding_click(conn, binding, token: str, parsed: ParsedOnboardingClick,
                            cipher, *, model_cipher=None) -> str:
    """Verify signed token + actor binding and enqueue the whitelisted quick-action task."""
    if parsed.corp_id not in (None, binding.tenant_id):
        raise PermissionError("corpId mismatch")
    verified = verify_onboarding_token(
        cipher, token,
        tenant_id=binding.tenant_id, installation_id=binding.installation_id,
        actor=parsed.user_id, card_id=parsed.card_biz_id,
    )
    if verified is None:
        raise PermissionError("missing onboarding token")

    conversation = _resolve_card_conversation(
        conn, binding.tenant_id, binding.installation_id, verified.actor, parsed.card_biz_id,
        parsed.open_conversation_id,
    )
    if parsed.action == ACTION_START_AUTHORIZE:
        event_key = f"onboarding:{parsed.card_biz_id}:{parsed.action}"
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, conversation, "private", "authorize",
        ))
        return "authorize_queued"
    bucket = int(time()) // 10
    event_key = f"onboarding:{parsed.card_biz_id}:{parsed.action}:{bucket}"
    if parsed.action == ACTION_OPEN_HELP:
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, conversation, "private", "help",
        ))
        return "help_queued"
    if parsed.action == ACTION_CLEAR_MEMORY:
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, conversation, "private", memory_clear.COMMAND,
        ))
        return "memory_cleared"
    if parsed.action in (ACTION_TRY_CALENDAR, ACTION_TRY_TODOS):
        if model_cipher is None:
            raise PermissionError("model question cipher unavailable")
        question = "我今天有什么日程？" if parsed.action == ACTION_TRY_CALENDAR else "我有什么未完成待办？"
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, conversation, "private", "model_query",
        ), question=question, cipher=model_cipher)
        return "query_queued"
    raise ValueError("unsupported onboarding action")
