"""Transactional boundary for events normalized by a trusted inbound adapter."""
from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg import Connection, Error
from psycopg.pq import TransactionStatus

from eureka.ops.collector import ingress_event
from eureka.ops import detail
from eureka.identity.authorization import Principal, record_personal_activity
from eureka.integrations.dingtalk.todo import COMMAND as TODO_COMMAND, parse_todo_request, serialize_todo_request
from eureka.tasks.calendar_request import COMMAND as CALENDAR_COMMAND, parse_calendar_request
from eureka.tasks import memory_clear
from eureka.tasks.quoted_write import encode_question
from eureka.tasks.request_cancellation import COMMAND_WORDS, control_pending_request


QUESTION_CHOICE_EVENT_PREFIX = "model-question-choice:"
QUESTION_RESET_EVENT_PREFIX = "model-question-reset:"


@dataclass(frozen=True)
class InboundEvent:
    tenant_id: str
    installation_id: str
    event_key: str
    actor_ref: str
    conversation_ref: str
    conversation_kind: str = "unknown"
    command: str | None = None
    bot_user_ref: str | None = None


def receive(connection: Connection, event: InboundEvent, **payload) -> UUID:
    """Commit before returning to an ACK sender. A replay returns its original task."""
    if connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("receive requires its own transaction")
    if isinstance(event.event_key, str) and (
        event.event_key.startswith(QUESTION_CHOICE_EVENT_PREFIX)
        or event.event_key.startswith(QUESTION_RESET_EVENT_PREFIX)
    ):
        raise ValueError("reserved inbox event key")
    task_id = _receive(connection, event, user_action=True, **payload)
    if event.command in {"model_query", "group_interaction"}:
        ingress_event(event, task_id)
        binding = detail.target(event.tenant_id, event.installation_id, task_id,
                                event.actor_ref, event.conversation_ref, event.conversation_kind)
        if binding:
            question = payload.get("question") or getattr(payload.get("group_payload"), "question", "")
            detail.record(binding, "question", "question", question)
    return task_id


def _receive(connection, event, *, question=None, calendar_request=None, todo_request=None, todo_draft=None,
             group_payload=None, quoted_write=None, cipher=None, user_action=False, on_received=None,
             sender_display_name=None, track_activity=False):
    if (event.command == "group_interaction") != (group_payload is not None):
        raise ValueError("unexpected group interaction payload")
    if group_payload is not None and (
        cipher is None or event.conversation_kind not in ("private", "group")
        or (event.conversation_kind == "group" and group_payload.group != event.conversation_ref)
    ):
        raise ValueError("invalid group interaction")
    if (event.command == "model_query") != (question is not None):
        raise ValueError("unexpected task payload")
    if quoted_write is not None and question is None:
        raise ValueError("quoted write requires a private model question")
    if question is not None and (
        event.conversation_kind != "private" or cipher is None
        or not isinstance(question, str) or not 1 <= len(question.encode()) <= 2048
    ):
        raise ValueError("invalid private model question")
    if calendar_request is not None:
        if event.command != CALENDAR_COMMAND or event.conversation_kind != "private" or cipher is None:
            raise ValueError("unexpected calendar request")
        parse_calendar_request(calendar_request)
    if todo_request is not None and todo_draft is not None:
        raise ValueError("todo subject and draft are mutually exclusive")
    if todo_request is not None:
        todo_draft = serialize_todo_request({"subject": todo_request})
    if todo_draft is not None:
        if event.command != TODO_COMMAND or event.conversation_kind != "private" or cipher is None:
            raise ValueError("unexpected todo request")
        parse_todo_request(todo_draft)
    fields = (event.tenant_id, event.installation_id, event.event_key,
              event.actor_ref, event.conversation_ref)
    if not all(isinstance(value, str) and value.strip() for value in fields):
        raise ValueError("incomplete event identity")
    if event.command in {*COMMAND_WORDS.values(), memory_clear.COMMAND} and event.conversation_kind != "private":
        raise ValueError("request controls require a private chat")
    installation = fields[:2]
    identity = fields[:3]
    content = (*fields, event.conversation_kind, event.command)
    with connection.transaction():
        # TODO: use proper db crm integration
        allowed = connection.execute("""
            SELECT 1 FROM installations
            WHERE tenant_id = %s AND installation_id = %s AND active FOR SHARE
        """, installation).fetchone()
        if not allowed:
            raise PermissionError("inactive or unknown installation")
        # Serialize only the short enqueue transaction. Transaction start times can
        # be inverted when two Stream callbacks race for the same private chat.
        received_at = None
        if event.command in {"model_query", memory_clear.COMMAND, *COMMAND_WORDS.values()}:
            scope = (*installation, event.actor_ref, event.conversation_ref)
            memory_clear.lock_context_scope(connection, scope)
            received_at, = connection.execute("""
                SELECT GREATEST(clock_timestamp(), max(received_at) + interval '1 microsecond')
                FROM event_inbox
                WHERE (tenant_id,installation_id,actor_ref,conversation_ref)=(%s,%s,%s,%s)
                  AND conversation_kind='private' AND command IN ('model_query', %s)
            """, (*scope, memory_clear.COMMAND)).fetchone()
        inserted = connection.execute("""
            INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                     conversation_kind, command, bot_user_ref, received_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()))
            ON CONFLICT DO NOTHING RETURNING event_key
        """, (*content, event.bot_user_ref, received_at)).fetchone()
        if not inserted:
            row = connection.execute("""
                SELECT t.task_id, e.actor_ref, e.conversation_ref, e.conversation_kind, e.command
                FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE tenant_id = %s AND installation_id = %s AND event_key = %s
            """, identity).fetchone()
            if row is None or row[1:] != content[3:]:
                raise ValueError("conflicting event replay")
            return row[0]
        task_id = uuid4()
        connection.execute("""
            INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status)
            VALUES (%s, %s, %s, %s, 'QUEUED')
        """, (*identity, task_id))
        if track_activity and user_action and event.command == "model_query" and event.conversation_kind == "private":
            # A projection failure must not roll back the authoritative inbox.
            try:
                with connection.transaction():
                    connection.execute("""
                        INSERT INTO message_activity (tenant_id,installation_id,task_id) VALUES (%s,%s,%s)
                    """, (*installation,task_id))
            except Error:
                pass
        if event.command == memory_clear.COMMAND:
            memory_clear.complete_clear(connection, event, task_id)
            return task_id
        if event.command in COMMAND_WORDS.values():
            control_pending_request(connection, event, task_id)
            return task_id
        connection.execute("""
            INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s, %s, %s)
        """, (*installation, task_id))
        if question is not None:
            packed = encode_question(question, quoted_write, sender_display_name=sender_display_name)
            sealed = cipher.seal_question(Principal(*installation, event.actor_ref), task_id, packed)
            connection.execute("""
                INSERT INTO eureka_secrets.model_questions (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (*installation, task_id, sealed))
        if calendar_request is not None:
            sealed = cipher.seal_calendar_request(Principal(*installation, event.actor_ref), task_id, calendar_request)
            connection.execute("""
                INSERT INTO eureka_secrets.calendar_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (*installation, task_id, sealed))
        if todo_draft is not None:
            sealed = cipher.seal_todo_request(Principal(*installation, event.actor_ref), task_id, todo_draft)
            connection.execute("""
                INSERT INTO eureka_secrets.todo_requests (tenant_id, installation_id, task_id, ciphertext)
                VALUES (%s,%s,%s,%s)
            """, (*installation, task_id, sealed))
        if group_payload is not None:
            principal = Principal(*installation, event.actor_ref)
            sealed = cipher.seal_group_payload(principal, task_id, "request", group_payload.encode())
            connection.execute("""
                INSERT INTO eureka_secrets.group_interaction_payloads
                  (tenant_id,installation_id,task_id,part,ciphertext)
                VALUES (%s,%s,%s,'request',%s)
            """, (*installation, task_id, sealed))
        if user_action and (
            event.command in {"self_profile", "model_query", CALENDAR_COMMAND, TODO_COMMAND}
            or group_payload is not None and group_payload.action not in {"help", "private_command", "resume_unavailable"}
        ):
            record_personal_activity(connection, Principal(*installation, event.actor_ref))
    if on_received is not None:
        on_received(event.conversation_ref, event.event_key)
    return task_id
