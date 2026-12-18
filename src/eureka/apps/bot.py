"""Stream process entry point for one explicitly configured installation."""
import asyncio
import json
import logging
import os

import psycopg
from dingtalk_stream import AckMessage, Credential, DingTalkStreamClient
from dingtalk_stream.handlers import CallbackHandler

from eureka.agent.telemetry import RuntimeJsonFormatter, configure_runtime_logging, log_fields
from eureka.identity.admission import actor_admitted
from eureka.apps.write_pilot import WritePilot
from eureka.identity.installations import is_active_installation
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.batch_selection import handle_batch_form_callback, parse_stream_form_callback
from eureka.tasks.question_card import handle_question_form_callback

logger = logging.getLogger(__name__)


class InboxHandler(CallbackHandler):
    def __init__(self, binding, database_url, *, authorization_enabled=False, profile_enabled=False,
                 model_cipher=None, calendar_pilot=None, todo_pilot=None,
                 todo_mcp_actor=None, private_members=None, group_interaction_enabled=False, receipt_sender=None):
        super().__init__()
        self.receipt_sender = receipt_sender
        self.binding = binding
        self.database_url = database_url
        self.authorization_enabled = authorization_enabled
        self.profile_enabled = profile_enabled
        self.model_cipher = model_cipher
        self.calendar_pilot = calendar_pilot
        self.todo_pilot = todo_pilot
        self.todo_mcp_actor = todo_mcp_actor
        self.private_members = private_members
        self.group_interaction_enabled = group_interaction_enabled

    def persist(self, topic, data, on_received=None):
        with psycopg.connect(self.database_url, connect_timeout=5) as connection:
            return accept_callback(connection, self.binding, topic, data,
                                   authorization_enabled=self.authorization_enabled,
                                   profile_enabled=self.profile_enabled, model_cipher=self.model_cipher,
                                   calendar_confirmation_cipher=self.calendar_pilot.cipher if self.calendar_pilot else None,
                                   calendar_pilot_actor=self.calendar_pilot.actor if self.calendar_pilot else None,
                                   todo_confirmation_cipher=self.todo_pilot.cipher if self.todo_pilot else None,
                                   todo_pilot_actor=self.todo_pilot.actor if self.todo_pilot else None,
                                   todo_mcp_actor=self.todo_mcp_actor,
                                   private_members=self.private_members, on_received=on_received,
                                   group_interaction_enabled=self.group_interaction_enabled)

    async def process(self, callback):
        try:
            loop = asyncio.get_running_loop()
            def schedule_receipt(conversation, message):
                loop.call_soon_threadsafe(loop.run_in_executor, None, self.receipt_sender, conversation, message)

            task_id = await asyncio.to_thread(self.persist, callback.headers.topic, callback.data,
                                              schedule_receipt if self.receipt_sender else None)
        except (PermissionError, ValueError):
            logger.info("stream callback outcome=rejected", extra=log_fields("stream_ingress", outcome="rejected"))
            return AckMessage.STATUS_BAD_REQUEST, "rejected"
        except psycopg.Error:
            logger.warning("stream callback outcome=db_unavailable",
                           extra=log_fields("stream_ingress", outcome="db_unavailable"))
            return AckMessage.STATUS_SYSTEM_EXCEPTION, "storage unavailable"
        outcome = "accepted" if task_id is not None else "ignored"
        logger.info("stream callback outcome=%s", outcome,
                    extra=log_fields("stream_ingress", task_id=task_id, outcome=outcome))
        return AckMessage.STATUS_OK, "ok"


class FormCardCallbackHandler(CallbackHandler):
    def __init__(self, binding, database_url, *, calendar_pilot=None, todo_pilot=None,
                 doc_cipher=None, sender, private_members=None, question_grant_cipher=None):
        super().__init__()
        self.binding = binding
        self.database_url = database_url
        self.calendar_pilot = calendar_pilot
        self.todo_pilot = todo_pilot
        self.doc_cipher = doc_cipher
        self.question_grant_cipher = question_grant_cipher
        self.sender = sender
        self.private_members = private_members

    def handle(self, data):
        parsed = parse_stream_form_callback(data)
        if parsed is None:
            return "ignored", "SKIPPED"
        if self.private_members is not None and parsed.user_id not in self.private_members:
            raise PermissionError("actor not in private members allowlist")
        if self.doc_cipher is None:
            allowed_actors = {
                pilot.actor for pilot in (self.calendar_pilot, self.todo_pilot)
                if pilot is not None and pilot.actor is not None
            }
            if allowed_actors and not any(actor_admitted(parsed.user_id, actors) for actors in allowed_actors):
                raise PermissionError("actor does not match admitted form card pilot")
        with psycopg.connect(self.database_url, connect_timeout=5) as connection:
            outcome = (handle_question_form_callback(connection, self.binding, parsed,
                                                      self.question_grant_cipher, self.doc_cipher)
                       if self.question_grant_cipher is not None and self.doc_cipher is not None else None)
            if outcome is None:
                outcome = handle_batch_form_callback(
                    connection, self.binding, parsed,
                    self.calendar_pilot.cipher if self.calendar_pilot is not None else None,
                    todo_cipher=self.todo_pilot.cipher if self.todo_pilot is not None else None,
                    doc_cipher=self.doc_cipher,
                    calendar_actor=self.calendar_pilot.actor if self.calendar_pilot is not None else None,
                    todo_actor=self.todo_pilot.actor if self.todo_pilot is not None else None,
                )
        if outcome.status.startswith("already_"):
            return outcome.status, "SKIPPED"
        updated = self.sender.update_form_card(
            out_track_id=str(outcome.batch_id),
            card_param_map=outcome.card_params,
        )
        return outcome.status, updated

    async def process(self, callback):
        try:
            status, updated = await asyncio.to_thread(self.handle, callback.data)
        except (PermissionError, ValueError) as exc:
            logger.warning("stream form card outcome=rejected", extra=log_fields(
                "stream_form_card", outcome="rejected", error_type=type(exc).__name__,
            ))
            return AckMessage.STATUS_BAD_REQUEST, "rejected"
        except psycopg.Error:
            logger.warning("stream form card outcome=db_unavailable",
                           extra=log_fields("stream_form_card", outcome="db_unavailable"))
            return AckMessage.STATUS_SYSTEM_EXCEPTION, "storage unavailable"
        logger.info("stream form card outcome=%s", status, extra=log_fields(
            "stream_form_card", outcome=status, delivery_status=updated,
        ))
        return AckMessage.STATUS_OK, {}


def parse_private_members(value):
    if value is None:
        return None
    try:
        members = json.loads(value)
    except ValueError:
        raise ValueError("EUREKA_PRIVATE_MEMBERS must be a JSON list of staff IDs") from None
    if not isinstance(members, list) or not all(
        isinstance(member, str) and member and not any(c.isspace() for c in member)
        for member in members
    ):
        raise ValueError("EUREKA_PRIVATE_MEMBERS must be a JSON list of staff IDs")
    return frozenset(members)


def main():
    configure_runtime_logging()
    binding = StreamBinding(os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"],
                            os.environ["DINGTALK_ROBOT_CODE"])
    database_url = os.environ["DATABASE_URL"]
    try:
        with psycopg.connect(database_url, connect_timeout=5) as conn:
            if not is_active_installation(conn, binding.tenant_id, binding.installation_id):
                raise SystemExit("Stream installation is unregistered or inactive")
    except psycopg.Error:
        raise SystemExit("Stream database unavailable") from None
    logger = logging.getLogger("eureka.stream")
    logger.propagate = False
    handler = logging.StreamHandler()
    # SDK messages can include connection tickets and entire callback payloads.
    handler.setFormatter(RuntimeJsonFormatter())
    logger.addHandler(handler)
    client = DingTalkStreamClient(
        Credential(os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"]),
        logger=logger,
    )
    model_cipher = (CredentialCipher(os.environ["EUREKA_MODEL_QUESTION_KEY"])
                    if os.getenv("EUREKA_MODEL_ASK_ENABLED") == "1" else None)
    todo_mcp_actor = os.getenv("EUREKA_TODO_MCP_ACTOR") if os.getenv("EUREKA_TODO_MCP_ENABLED") == "1" else None
    calendar_pilot = WritePilot.from_env("CALENDAR")
    todo_pilot = WritePilot.from_env("TODO")
    private_members = parse_private_members(os.getenv("EUREKA_PRIVATE_MEMBERS"))
    sender = RobotReplies(os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"], binding.robot_code)
    handler = InboxHandler(binding, database_url, receipt_sender=sender.mark_received,
                           authorization_enabled=os.getenv("EUREKA_OAUTH_ENABLED") == "1",
                           profile_enabled=os.getenv("EUREKA_SELF_PROFILE_ENABLED") == "1",
                           model_cipher=model_cipher, calendar_pilot=calendar_pilot,
                           todo_pilot=todo_pilot,
                           todo_mcp_actor=todo_mcp_actor,
                           private_members=private_members,
                           group_interaction_enabled=os.getenv("EUREKA_GROUP_INTERACTION_ENABLED") == "1")
    client.register_callback_handler(BOT_TOPIC, handler)
    if os.getenv("EUREKA_FORM_CARD_ENABLED") == "1" and (
        calendar_pilot is not None or todo_pilot is not None or model_cipher is not None
    ):
        sender = RobotReplies(
            os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"],
            os.environ["DINGTALK_ROBOT_CODE"],
        )
        form_handler = FormCardCallbackHandler(
            binding, database_url, calendar_pilot=calendar_pilot, todo_pilot=todo_pilot,
            doc_cipher=model_cipher, sender=sender, private_members=private_members,
            question_grant_cipher=(CredentialCipher(os.environ["EUREKA_CREDENTIAL_KEY"])
                                   if model_cipher is not None and os.getenv("EUREKA_CREDENTIAL_KEY") else None),
        )
        client.register_callback_handler(CallbackHandler.TOPIC_CARD_CALLBACK, form_handler)
    client.start_forever()


if __name__ == "__main__":
    main()
