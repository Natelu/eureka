"""Process help tasks and send pending replies for one configured installation."""
import logging
import os
import time
from functools import partial

import psycopg

from eureka.identity.admission import actor_list
from eureka.agent.planner import ChatPlanner
from eureka.agent.group_summary import GroupSummarizer
from eureka.agent.telemetry import configure_runtime_logging, log_fields
from eureka.apps.card_callback import CardCallbackSettings
from eureka.apps.document_pilot import DocumentPilot
from eureka.apps.write_pilot import WritePilot
from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import (
    discard_expired_personal_grants, issue_next_authorization, process_revocation,
)
from eureka.identity.admission import calendar_read_admission
from eureka.identity.installations import is_active_installation
from eureka.identity.mcp_authorization import (
    PROVIDER_TODO_MCP, discard_expired_mcp_states, issue_next_mcp_authorization,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
from eureka.integrations.dingtalk.oauth import send_invitation
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.integrations.dingtalk.todo_mcp import TodoMcpSettings, send_todo_mcp_invitation
from eureka.tasks.ai_card_stream import (
    DEFAULT_AI_CARD_CONTENT_KEY, DEFAULT_AI_CARD_TEMPLATE_ID,
)
from eureka.tasks.batch_selection import discard_expired_batch_selections
from eureka.tasks.calendar_jobs import discard_expired_calendar_requests
from eureka.tasks.delivery import deliver_one, verify_one
from eureka.tasks.document_jobs import discard_expired_document_payloads, process_document_search
from eureka.tasks.help_reply import process_help
from eureka.tasks.group_interaction import discard_group_payloads, parse_public_groups, process_group_interaction
from eureka.tasks.model_query import discard_expired_questions, process_model_query
from eureka.tasks.profile_check import process_profile_check
from eureka.tasks.todo_jobs import discard_expired_todo_requests
from eureka.tasks.write_operations import discard_expired_write_plans
from eureka.tools.gateway import run_calendar_batch_pilot, run_calendar_pilot, run_todo_pilot


def main():
    configure_runtime_logging()
    tenant = os.environ["DINGTALK_TENANT_ID"]
    installation = os.environ["DINGTALK_INSTALLATION_ID"]
    database = os.environ["DATABASE_URL"]
    oauth = OAuthSettings.from_env()
    card_callback = CardCallbackSettings.from_env()
    conditional_todo_mode = "fixed" if os.getenv("EUREKA_CONDITIONAL_TODO_ENABLED") == "1" else None
    message_search_followup = False
    if os.getenv("EUREKA_MESSAGE_SEARCH_FOLLOWUP_ENABLED") == "1":
        message_search_followup = os.getenv("EUREKA_MESSAGE_SEARCH_FOLLOWUP_MODE", "loop")
        if message_search_followup not in {"fixed", "loop"}:
            raise ValueError("invalid message search follow-up mode")
    form_card_enabled = os.getenv("EUREKA_FORM_CARD_ENABLED") == "1"
    ai_card_enabled = os.getenv("EUREKA_AI_CARD_ENABLED") == "1"
    ai_card_template_id = os.getenv("EUREKA_AI_CARD_TEMPLATE_ID") or DEFAULT_AI_CARD_TEMPLATE_ID
    ai_card_content_key = os.getenv("EUREKA_AI_CARD_CONTENT_KEY") or DEFAULT_AI_CARD_CONTENT_KEY
    calendar_pilot = WritePilot.from_env("CALENDAR")
    todo_pilot = WritePilot.from_env("TODO")
    todo_mcp = TodoMcpSettings.from_env()
    dws_mcp = DwsMcpSettings.from_env()
    document_pilot = DocumentPilot.from_env()
    profile_enabled = oauth is not None and os.getenv("EUREKA_SELF_PROFILE_ENABLED") == "1"
    planner = ChatPlanner.from_env() if profile_enabled and os.getenv("EUREKA_MODEL_ASK_ENABLED") == "1" else None
    question_cipher = CredentialCipher(os.environ["EUREKA_MODEL_QUESTION_KEY"]) if planner else None
    group_enabled = question_cipher is not None and os.getenv("EUREKA_GROUP_INTERACTION_ENABLED") == "1"
    group_summarizer = GroupSummarizer.from_env() if group_enabled else None
    public_groups = parse_public_groups(os.getenv("EUREKA_GROUP_PUBLIC_CONVERSATIONS")) if group_enabled else ()
    calendar_read_actor = calendar_read_admission(
        os.getenv("EUREKA_CALENDAR_READ_ACTOR"), os.getenv("EUREKA_CALENDAR_READ_ACTORS"),
    )
    todo_read_actors = set(dws_mcp.actors) if dws_mcp else set()
    group_search_actors = dws_mcp.actors if dws_mcp and dws_mcp.group_search_enabled else ()
    group_messages_actors = dws_mcp.actors if dws_mcp and dws_mcp.group_messages_enabled else ()
    doc_search_actors = dws_mcp.actors if dws_mcp and dws_mcp.doc_search_enabled else ()
    if todo_mcp is not None:
        todo_read_actors.add(todo_mcp.actor)
    if todo_pilot is not None:
        todo_read_actors.update(actor_list(todo_pilot.actor))
    sender = RobotReplies(
        os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"],
        os.environ["DINGTALK_ROBOT_CODE"], authorization_enabled=oauth is not None,
        profile_enabled=profile_enabled, model_enabled=planner is not None,
        calendar_read_actor=calendar_read_actor,
        calendar_write_actor=calendar_pilot.actor if calendar_pilot else None,
        todo_read_actors=todo_read_actors,
        todo_write_actor=todo_pilot.actor if todo_pilot else None,
        contact_search_actors=dws_mcp.actors if dws_mcp else (),
        group_search_actors=group_search_actors,
        group_messages_actors=group_messages_actors,
        doc_search_actors=doc_search_actors,
        document_actor=document_pilot.actor if document_pilot else None,
        form_card_enabled=form_card_enabled,
    )
    invite = partial(send_invitation, settings=oauth, sender=sender,
                     profile_enabled=profile_enabled,
                     calendar_read_actor=calendar_read_actor,
                     calendar_write_actor=calendar_pilot.actor if calendar_pilot else None,
                     todo_write_actor=todo_pilot.actor if todo_pilot else None) if oauth else None
    todo_mcp_invite = partial(send_todo_mcp_invitation, settings=todo_mcp, sender=sender) if todo_mcp else None
    while True:
        try:
            with psycopg.connect(database, connect_timeout=5) as conn:
                with conn.transaction():
                    if not is_active_installation(conn, tenant, installation):
                        raise SystemExit("Worker installation is unregistered or inactive")
                next_cleanup = 0.0
                while True:
                    if time.monotonic() >= next_cleanup:
                        discard_expired_personal_grants(conn, tenant, installation)
                        discard_expired_questions(conn, tenant, installation)
                        discard_expired_calendar_requests(conn, tenant, installation)
                        discard_expired_todo_requests(conn, tenant, installation)
                        discard_expired_document_payloads(conn, tenant, installation)
                        discard_expired_write_plans(conn, tenant, installation)
                        discard_expired_batch_selections(conn, tenant, installation)
                        discard_expired_mcp_states(conn, tenant, installation)
                        discard_group_payloads(conn, tenant, installation)
                        next_cleanup = time.monotonic() + 60
                    revoked = oauth and process_revocation(conn, tenant, installation)
                    task = process_help(conn, tenant, installation)
                    issued = oauth and issue_next_authorization(
                        conn, tenant, installation, oauth.redirect_uri, oauth.cipher.seal_state,
                    )
                    issued_mcp = todo_mcp and issue_next_mcp_authorization(
                        conn, tenant, installation, provider=PROVIDER_TODO_MCP,
                        redirect_uri=todo_mcp.redirect_uri, cipher=todo_mcp.cipher,
                    )
                    checked_profile = profile_enabled and process_profile_check(
                        conn, tenant, installation, oauth.cipher, oauth=oauth,
                    )
                    model_task = planner and process_model_query(
                        conn, tenant, installation, oauth.cipher, planner, question_cipher,
                        oauth=oauth, calendar_actor=calendar_read_actor,
                        calendar_pilot=calendar_pilot, todo_pilot=todo_pilot, todo_mcp=todo_mcp,
                        dws_mcp=dws_mcp, form_card_enabled=form_card_enabled,
                        ai_card_sender=sender if ai_card_enabled else None,
                        ai_card_template_id=ai_card_template_id,
                        ai_card_content_key=ai_card_content_key, message_search_followup=message_search_followup,
                        conditional_todo_mode=conditional_todo_mode, document_pilot=document_pilot,
                    )
                    group_task = group_enabled and process_group_interaction(
                        conn, tenant, installation, question_cipher, group_summarizer,
                        oauth=oauth, dws_mcp=dws_mcp, public_groups=public_groups,
                        planner=planner, calendar_pilot=calendar_pilot,
                        form_card_enabled=form_card_enabled,
                    )
                    calendar_task = calendar_pilot and run_calendar_pilot(conn, oauth, calendar_pilot)
                    calendar_batch_task = (
                        calendar_pilot or todo_pilot or (doc_search_actors and question_cipher)
                    ) and run_calendar_batch_pilot(
                        conn, oauth, calendar_pilot, todo_pilot=todo_pilot, dws_mcp=dws_mcp,
                        doc_cipher=question_cipher if doc_search_actors else None,
                        sender=sender if form_card_enabled else None,
                    )
                    todo_task = todo_pilot and run_todo_pilot(conn, oauth, todo_pilot, dws_mcp=dws_mcp)
                    document_task = document_pilot and process_document_search(conn, oauth, document_pilot)
                    sent = deliver_one(conn, tenant, installation, sender, invite=invite,
                                       todo_mcp_invite=todo_mcp_invite,
                                       profile_enabled=profile_enabled,
                                       calendar_confirmation_cipher=calendar_pilot.cipher if calendar_pilot else None,
                                       calendar_pilot_actor=calendar_pilot.actor if calendar_pilot else None,
                                       todo_confirmation_cipher=todo_pilot.cipher if todo_pilot else None,
                                       todo_pilot_actor=todo_pilot.actor if todo_pilot else None,
                                       todo_mcp_actor=todo_mcp.actor if todo_mcp else None,
                                       dws_mcp_actors=dws_mcp.actors if dws_mcp else None,
                                       group_search_actors=group_search_actors,
                                       group_messages_actors=group_messages_actors,
                                       doc_search_actors=doc_search_actors,
                                       doc_batch_cipher=question_cipher if doc_search_actors else None,
                                       document_pilot=document_pilot, oauth=oauth,
                                       calendar_read_actor=calendar_read_actor,
                                       card_callback=card_callback,
                                       form_card_enabled=form_card_enabled,
                                       group_cipher=question_cipher if group_enabled else None,
                                       public_groups=public_groups,
                                       ai_card_content_key=ai_card_content_key)
                    checked = verify_one(conn, tenant, installation, sender)
                    if task is None and not any((revoked, issued, issued_mcp, checked_profile, model_task,
                                                 calendar_task, calendar_batch_task, todo_task, document_task,
                                                 group_task, sent, checked)):
                        time.sleep(1)
        except psycopg.OperationalError:
            logging.error("Worker database unavailable", extra=log_fields("worker_database_unavailable"))
            time.sleep(3)


if __name__ == "__main__":
    main()
