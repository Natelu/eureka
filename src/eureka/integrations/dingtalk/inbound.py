"""Normalize the supported command from an authenticated Stream connection."""
from dataclasses import dataclass
from uuid import UUID

from psycopg import Connection

from eureka.identity.admission import actor_admitted, valid_employee
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND
from eureka.tasks.calendar_confirmation import CONFIRM_COMMAND, accept_calendar_confirmation
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND, PROPOSE_COMMAND
from eureka.tasks.group_intent import HELP_CMD, GroupRequest, parse_group_request, parse_resume
from eureka.tasks.group_interaction import COMMAND as GROUP_INTERACTION, resume_group_request
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks import memory_clear
from eureka.tools.doc_tools import FIND_DOC_COMMAND
from eureka.workplace.message_text import strip_eureka_address
from eureka.tasks.request_cancellation import COMMAND_WORDS
from eureka.tasks.todo_confirmation import (
    CONFIRM_COMMAND as CONFIRM_TODO, PROPOSE_COMMAND as PROPOSE_TODO, accept_todo_confirmation,
)

BOT_TOPIC = "/v1.0/im/bot/messages/get"


@dataclass(frozen=True)
class StreamBinding:
    tenant_id: str
    installation_id: str
    robot_code: str


def _extract_message_text(data: dict) -> tuple[bool, str | None]:
    """Extract plain text from DingTalk 'text' or 'richText' callbacks.

    Returns `(supported, content)`: `(False, None)` falls back to help (non-text carrier),
    `(True, None)` indicates malformed text payload (raises ValueError).
    """
    msgtype = data.get("msgtype")
    if msgtype == "text" and isinstance(data.get("text"), dict):
        content = data["text"].get("content")
        return True, content if isinstance(content, str) else None
    if msgtype == "richText" and isinstance(data.get("content"), dict):
        items = data["content"].get("richText")
        if isinstance(items, list):
            parts = [
                item["text"].strip()
                for item in items
                if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()
            ]
            if parts:
                return True, " ".join(parts)
    return False, None


def accept_callback(connection: Connection, binding: StreamBinding, topic: str, data: dict,
                    *, authorization_enabled=False, profile_enabled=False, model_cipher=None,
                    calendar_confirmation_cipher=None, calendar_pilot_actor=None,
                    todo_confirmation_cipher=None, todo_pilot_actor=None,
                    todo_mcp_actor=None, group_interaction_enabled=False, on_received=None, agent_activity_enabled=False) -> UUID | None:
    """Return a committed task or None for an intentionally ignored event."""
    if not isinstance(data, dict):
        raise ValueError("invalid callback data")
    if topic != BOT_TOPIC:
        raise ValueError("unexpected Stream topic")
    if not all(isinstance(v, str) and v.strip() for v in (
        binding.tenant_id, binding.installation_id, binding.robot_code
    )):
        raise ValueError("incomplete Stream binding")
    if (data.get("senderCorpId") != binding.tenant_id
            or data.get("chatbotCorpId") != binding.tenant_id
            or data.get("robotCode") != binding.robot_code):
        raise PermissionError("callback identity differs from Stream binding")
    if not all(isinstance(data.get(k), str) and data[k].strip() for k in ("senderId", "chatbotUserId")):
        raise ValueError("missing sender or chatbot identity")
    if data["senderId"] == data["chatbotUserId"]:
        return None
    conversation_type = data.get("conversationType")
    if conversation_type not in ("1", "2"):
        raise ValueError("unsupported conversation type")
    kind = "private" if conversation_type == "1" else "group"
    staff = data.get("senderStaffId")
    if not valid_employee(staff):
        raise ValueError("missing or invalid employee identity")
    if kind == "group" and data.get("isInAtList") is not True:
        return None
    bot_user_ref = data["chatbotUserId"]
    if len(bot_user_ref) > 256 or any(ch.isspace() or not ch.isprintable() for ch in bot_user_ref):
        bot_user_ref = None
    supported, content = _extract_message_text(data)
    if not supported:
        return receive(connection, InboundEvent(
            binding.tenant_id, binding.installation_id, data.get("msgId"),
            data.get("senderStaffId"), data.get("conversationId"), kind, "help",
        ))
    if not isinstance(content, str):
        raise ValueError("unhandled command")
    command = content.strip().replace("\r\n", "\n").removesuffix("\n由 AI 代发").rstrip()
    if kind == "group":
        command = strip_eureka_address(command)
    if command == memory_clear.WORD:
        if kind != "private" or not authorization_enabled or not profile_enabled or model_cipher is None:
            return None
        return receive(connection, InboundEvent(
            binding.tenant_id, binding.installation_id, data.get("msgId"),
            data.get("senderStaffId"), data.get("conversationId"), kind, memory_clear.COMMAND, bot_user_ref,
        ))
    if group_interaction_enabled and model_cipher is not None:
        actor, conversation = data.get("senderStaffId"), data.get("conversationId")
        event = InboundEvent(binding.tenant_id, binding.installation_id, data.get("msgId"),
                             actor, conversation, kind, GROUP_INTERACTION, bot_user_ref)
        if kind == "group":
            if not command or HELP_CMD.fullmatch(command):
                request = parse_group_request(command, data, conversation)
            elif command.startswith("/") and not command.startswith("/ask "):
                request = GroupRequest("private_command", conversation)
            else:
                request = parse_group_request(command.removeprefix("/ask "), data, conversation)
            return receive(connection, event, group_payload=request, cipher=model_cipher)
        resume = parse_resume(command)
        if resume is not None:
            if not authorization_enabled or not profile_enabled:
                return None
            if not all(isinstance(value, str) and value.strip() for value in (
                event.event_key, event.actor_ref, event.conversation_ref,
            )):
                raise ValueError("missing private continuation identity")
            return resume_group_request(connection, event, model_cipher, *resume)
    if todo_confirmation_cipher is not None and command.startswith((PROPOSE_TODO + " ", CONFIRM_TODO + " ")):
        actor, conversation = data.get("senderStaffId"), data.get("conversationId")
        if kind != "private" or not todo_pilot_actor or not actor_admitted(actor, todo_pilot_actor):
            return None
        if not isinstance(conversation, str) or not conversation.strip():
            raise ValueError("missing todo conversation")
        if command.startswith(CONFIRM_TODO + " "):
            return accept_todo_confirmation(
                connection, Principal(binding.tenant_id, binding.installation_id, actor),
                conversation, command, todo_confirmation_cipher,
            )
        return receive(connection, InboundEvent(
            binding.tenant_id, binding.installation_id, data.get("msgId"), actor, conversation, kind, TODO_COMMAND,
        ), todo_request=command.removeprefix(PROPOSE_TODO + " "), cipher=todo_confirmation_cipher)
    question = None
    if calendar_confirmation_cipher is not None and command.startswith(PROPOSE_COMMAND + " "):
        if kind != "private" or not calendar_pilot_actor or not actor_admitted(data.get("senderStaffId"), calendar_pilot_actor):
            return None
        return receive(connection, InboundEvent(
            binding.tenant_id, binding.installation_id, data.get("msgId"),
            data.get("senderStaffId"), data.get("conversationId"), kind, CALENDAR_COMMAND,
        ), calendar_request=command.removeprefix(PROPOSE_COMMAND + " "), cipher=calendar_confirmation_cipher)
    if calendar_confirmation_cipher is not None and command.startswith(CONFIRM_COMMAND + " "):
        if kind != "private":
            return None
        actor, conversation = data.get("senderStaffId"), data.get("conversationId")
        if calendar_pilot_actor and not actor_admitted(actor, calendar_pilot_actor):
            return None
        if not all(isinstance(value, str) and value.strip() for value in (actor, conversation)):
            raise ValueError("missing calendar confirmation identity")
        return accept_calendar_confirmation(
            connection, Principal(binding.tenant_id, binding.installation_id, actor),
            conversation, command, calendar_confirmation_cipher,
        )
    if command in {"/help", "帮助"}:
        command = "help"
    elif authorization_enabled and profile_enabled and model_cipher is not None and command in COMMAND_WORDS:
        if kind != "private":
            return None
        command = COMMAND_WORDS[command]
    elif authorization_enabled and command in {"/authorize", "授权"}:
        if kind != "private":
            return None
        command = "authorize"
    elif authorization_enabled and todo_mcp_actor and command in {"/authorize-todo", "待办授权"}:
        if kind != "private" or not actor_admitted(staff, todo_mcp_actor):
            return None
        command = "authorize_todo_mcp"
    elif authorization_enabled and command in {"/revoke", "撤销授权"}:
        if kind != "private":
            return None
        command = "revoke"
    elif authorization_enabled and profile_enabled and command == "/whoami":
        if kind != "private":
            return None
        command = "self_profile"
    elif (authorization_enabled and profile_enabled and model_cipher is not None
          and (command == FIND_DOC_COMMAND or command.startswith(FIND_DOC_COMMAND + " "))
          and len(command.encode()) <= 2048):
        if kind != "private":
            return None
        question = command
        command = "model_query"
    elif authorization_enabled and profile_enabled and model_cipher is not None and command.startswith("/ask "):
        if kind != "private":
            return None
        question = command.removeprefix("/ask ").strip()
        command = "model_query"
    elif kind == "private" and command and not command.startswith("/"):
        # TODO: add logging for this case, since it is a potential security risk if the model is not properly configured to handle untrusted input.
        if authorization_enabled and profile_enabled and model_cipher is not None and len(command.encode()) <= 2048:
            question = command
            command = "model_query"
        else:
            command = "help"
    else:
        raise ValueError("unhandled command")
    return receive(connection, InboundEvent(
        binding.tenant_id, binding.installation_id, data.get("msgId"),
        data.get("senderStaffId"), data.get("conversationId"), kind, command, bot_user_ref,
    ), question=question, cipher=model_cipher,
       on_received=on_received if command == "model_query" and not agent_activity_enabled else None,
       track_activity=agent_activity_enabled and command == "model_query",
       sender_display_name=data.get("senderNick") if command == "model_query" else None)
