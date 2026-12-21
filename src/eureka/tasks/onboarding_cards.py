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
ONBOARDING_TOKEN_PREFIX = "ob1."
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
    """Build grouped, scannable capability lines strictly from the employee's admitted permissions."""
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
        parts = []
        if can_cal_read:
            parts.append("查日程/空闲时段、查钉钉视频会议与入会链接")
        if can_cal_write:
            parts.append("约同事开会、批量改删与选人卡原地改时间" if can_contact else "创建/修改/取消本人日程")
        sections.append(f"📅 **日程与视频会议**：{'；'.join(parts)}（如「我今天有什么日程」「看第一场视频会议的入会信息」）")

    can_todo_read = actor_admitted(actor, getattr(sender, "todo_read_actors", ()))
    can_todo_write = actor_admitted(actor, getattr(sender, "todo_write_actor", None))
    if can_todo_read or can_todo_write:
        parts = []
        if can_todo_read or can_todo_write:
            parts.append("按状态/截止日期/高优先级查待办")
        if can_todo_write:
            parts.append("新建、指派同事、完成/修改/删除及批量操作" if can_contact else "新建/修改/完成个人待办")
        sections.append(f"✅ **待办管理**：{'；'.join(parts)}（如「查明天的高优先级待办」「周五前提交周报」）")

    can_group_search = actor_admitted(actor, getattr(sender, "group_search_actors", ()))
    can_group_msgs = actor_admitted(actor, getattr(sender, "group_messages_actors", ()))
    if can_contact or can_group_search or can_group_msgs:
        parts = []
        if can_contact:
            parts.append("找同事")
        if can_group_search:
            parts.append("找群与成员")
        if can_group_msgs:
            parts.append("搜消息、总结群讨论、查 @我 与未读会话")
        sections.append(f"💬 **群聊与通讯录**：{'、'.join(parts)}（如「今天谁@了我」「总结项目群今天的讨论」；群内 `@Eureka` 可总结本群或引用消息建待办）")

    if actor_admitted(actor, getattr(sender, "doc_search_actors", ())):
        sections.append(
            "📄 **文档与文件**：搜/读钉钉文档、PDF/Word/PPT/Excel、粘贴链接直读与指定文件夹检索（如「帮我找周报文档」「在 测试1 文件夹里找概念漂移」）"
        )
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
    caps = _card_capabilities(sender, actor)
    body_lines = [
        "我是你的钉钉个人办公助手，直接说人话就能帮你查日程、管待办、找消息、读文档。",
        "",
    ]
    if caps:
        body_lines.extend(f"- {line}" for line in caps[:3])
        body_lines.append("")
    body_lines.extend([
        "🔒 **安全边界**：所有数据仅按你的个人权限读取，涉及新增、修改或取消都会先弹确认卡片，经你确认后才执行。",
        "",
        "点击下方 **「开启个人授权」** 完成一次钉钉授权（5 分钟内有效），之后直接发送需求即可。",
        "",
        AI_SIGNATURE,
    ])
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
                    _action_button(ACTION_OPEN_HELP, "📖 查看完整功能", welcome=True),
                ],
                "actionOrientation": "HORIZONTAL",
                "id": "actions_welcome",
            },
        ],
    }


def build_help_card(sender, actor: str, *, authorized: bool) -> dict:
    """Build a categorized, scannable DingTalk StandardCard for /help with quick-start buttons."""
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
    can_clear = nl_ready

    lines: list[str] = []
    if caps:
        lines.append("**直接说话就能办**")
        lines.extend(f"- {line}" for line in caps)
        lines.append("")
        lines.append("🔒 所有新增、修改或取消均会先弹确认卡片，经你确认后才执行。")
        lines.append("")

    cmd_items = ["`/help` 查看帮助"]
    if getattr(sender, "authorization_enabled", False):
        cmd_items = ["`/authorize` 开启授权", "`/revoke` 撤销授权"]
        if getattr(sender, "profile_enabled", False) and getattr(sender, "model_enabled", False):
            cmd_items.append("`/clear` 重置对话")
        cmd_items.append("`/help` 查看帮助")
    lines.append("**常用命令**：" + " · ".join(cmd_items))
    if nl_ready:
        lines.append("长任务控制：`/pause-request` 暂停 · `/resume-request` 继续 · `/cancel-request` 撤回")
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
        if can_clear and len(buttons) < 3:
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
                "text": "Eureka 个人办公助手 · 使用指南",
            },
        },
        "contents": contents,
    }


def build_welcome_auth_sent_card() -> dict:
    """In-place update for the Welcome Card after the user clicks '开启个人授权'."""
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
                "text": "\n\n".join([
                    "✅ **已为你生成个人授权链接**，请在下方私聊消息中点击完成授权（5 分钟内有效）。",
                    "授权完成后，直接发送「我今天有什么日程」「我有什么未完成待办」即可开始体验。",
                    AI_SIGNATURE,
                ]),
                "id": "markdown_welcome",
            },
        ],
    }


def sign_onboarding_token(cipher, tenant_id: str, installation_id: str, actor: str,
                          card_id: UUID, *, now: int | None = None) -> str:
    """Create a compact URL-safe HMAC-signed token bound to one employee and card instance."""
    exp = int(time() if now is None else now) + ONBOARDING_TOKEN_TTL_SECONDS
    payload = json.dumps(
        {"t": tenant_id, "i": installation_id, "a": actor, "c": str(card_id), "e": exp},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    mac = cipher.onboarding_card_mac(body.encode("ascii"))
    return f"{ONBOARDING_TOKEN_PREFIX}{body}.{mac}"


@dataclass(frozen=True)
class OnboardingToken:
    tenant_id: str
    installation_id: str
    actor: str
    card_id: UUID
    expires_at: int


def verify_onboarding_token(cipher, token: str, *, tenant_id: str, installation_id: str,
                            now: int | None = None) -> OnboardingToken | None:
    """Verify an onboarding card callback token; return None if not an onboarding token, raise PermissionError if invalid."""
    if not isinstance(token, str) or not token.startswith(ONBOARDING_TOKEN_PREFIX):
        return None
    rest = token[len(ONBOARDING_TOKEN_PREFIX):]
    if "." not in rest:
        raise PermissionError("malformed onboarding token")
    body, mac = rest.rsplit(".", 1)
    expected = cipher.onboarding_card_mac(body.encode("ascii"))
    if not hmac.compare_digest(mac, expected):
        raise PermissionError("invalid onboarding token signature")
    try:
        padded = body + "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        card_id = UUID(data["c"])
        exp = int(data["e"])
    except (ValueError, KeyError, TypeError):
        raise PermissionError("invalid onboarding token payload") from None
    if data.get("t") != tenant_id or data.get("i") != installation_id or not valid_employee(data.get("a")):
        raise PermissionError("onboarding token scope mismatch")
    current = int(time() if now is None else now)
    if exp <= current:
        raise PermissionError("onboarding token expired")
    return OnboardingToken(tenant_id, installation_id, data["a"], card_id, exp)


@dataclass(frozen=True)
class ParsedOnboardingClick:
    corp_id: str | None
    card_biz_id: UUID
    user_id: str
    action: str
    card_kind: str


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
    card_private = content.get("cardPrivateData")
    params = card_private.get("params") if isinstance(card_private, dict) else content.get("params")
    if not isinstance(params, dict) or "onboarding_action" not in params:
        return None
    action = params.get("onboarding_action")
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        raise ValueError("unsupported onboarding action")
    card_kind = params.get("card_kind") if params.get("card_kind") in ("welcome", "help") else "help"
    user_id = payload.get("userId")
    if not valid_employee(user_id):
        raise ValueError("missing callback userId")
    raw_biz_id = payload.get("outTrackId") or payload.get("cardBizId")
    try:
        card_biz_id = UUID(str(raw_biz_id))
    except (ValueError, TypeError):
        raise ValueError("invalid onboarding cardBizId") from None
    corp_id = payload.get("corpId")
    if corp_id is not None and not isinstance(corp_id, str):
        raise ValueError("invalid corpId")
    return ParsedOnboardingClick(corp_id, card_biz_id, user_id, action, card_kind)


def handle_onboarding_click(conn, binding, token: str, parsed: ParsedOnboardingClick,
                            cipher, *, model_cipher=None) -> str:
    """Verify signed token + actor binding and enqueue the whitelisted quick-action task."""
    verified = verify_onboarding_token(
        cipher, token, tenant_id=binding.tenant_id, installation_id=binding.installation_id,
    )
    if verified is None:
        raise PermissionError("missing onboarding token")
    if parsed.corp_id not in (None, binding.tenant_id):
        raise PermissionError("corpId mismatch")
    if parsed.user_id != verified.actor or parsed.card_biz_id != verified.card_id:
        raise PermissionError("onboarding actor or card mismatch")

    event_key = f"onboarding:{parsed.card_biz_id}:{parsed.action}"
    if parsed.action == ACTION_START_AUTHORIZE:
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, verified.actor, "private", "authorize",
        ))
        return "authorize_queued"
    if parsed.action == ACTION_OPEN_HELP:
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, verified.actor, "private", "help",
        ))
        return "help_queued"
    if parsed.action == ACTION_CLEAR_MEMORY:
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, verified.actor, "private", memory_clear.COMMAND,
        ))
        return "memory_cleared"
    if parsed.action in (ACTION_TRY_CALENDAR, ACTION_TRY_TODOS):
        if model_cipher is None:
            raise PermissionError("model question cipher unavailable")
        question = "我今天有什么日程？" if parsed.action == ACTION_TRY_CALENDAR else "我有什么未完成待办？"
        receive(conn, InboundEvent(
            binding.tenant_id, binding.installation_id, event_key,
            verified.actor, verified.actor, "private", "model_query",
        ), question=question, cipher=model_cipher)
        return "query_queued"
    raise ValueError("unsupported onboarding action")
