"""Persist the send intent before attempting a non-idempotent robot reply."""
import logging
from time import monotonic

from psycopg.pq import TransactionStatus

from eureka.agent.telemetry import log_fields
from eureka.identity.admission import actor_admitted, actor_list
from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import TEMPLATE_AUTHORIZE_TODO_MCP
from eureka.integrations.dingtalk.reply import (
    CALENDAR_OUTCOME_REPLIES, CALENDAR_VERIFIED_REPLY, TODO_OUTCOME_REPLIES, TODO_VERIFIED_REPLY,
)
from eureka.tasks.ai_card_stream import DEFAULT_AI_CARD_CONTENT_KEY, close_cancelled_progress_card
from eureka.tasks.batch_selection import (
    FORM_CARD_TEMPLATE_ID, TEMPLATE_RESULT as BATCH_RESULT, TEMPLATE_SELECTION as BATCH_SELECTION,
    build_form_card_params, build_form_card_update, take_batch_result, take_batch_selection_card,
)
from eureka.tasks.calendar_read_reply import MESSAGE_TODO_NOTICE, TEMPLATE as CALENDAR_READ_REPLY, take_calendar_reply
from eureka.tasks.calendar_confirmation import TEMPLATE as CALENDAR_CONFIRMATION
from eureka.tasks.confirmation_card import (
    VERIFIED_CARD_LABELS, ConfirmationMessage, build_pending_card, build_resolved_card,
    delete_confirmation_card, lock_result_card, register_confirmation_card,
)
from eureka.tasks.contact_read_reply import TEMPLATE as CONTACT_READ_REPLY, take_contact_reply, take_group_reply
from eureka.tasks.document_jobs import TEMPLATE as DOCUMENT_REPLY, take_document_reply
from eureka.tasks.request_cancellation import REPLIES as REQUEST_CONTROL_REPLIES, REPLY_COMMANDS
from eureka.tasks.group_read_reply import TEMPLATE as GROUP_READ_REPLY
from eureka.tasks.private_confirmation import take_confirmation_entry
from eureka.tasks.todo_confirmation import TEMPLATE as TODO_CONFIRMATION
from eureka.tasks.todo_read_reply import MCP_TEMPLATE as TODO_MCP_READ_REPLY, TEMPLATE as TODO_READ_REPLY, take_todo_reply

OUTCOMES = {
    "calendar_failed_v1": ("calendar_write", "FAILED"),
    "calendar_unknown_v1": ("calendar_write", "UNKNOWN"),
    "todo_failed_v1": ("todo_write", "FAILED"),
    "todo_unknown_v1": ("todo_write", "UNKNOWN"),
}


logger = logging.getLogger(__name__)


def _deliver_write_result(conn, sender, card_callback, principal, task_id, command, message, fallback, *args):
    if card_callback is not None:
        try:
            card = lock_result_card(conn, principal, task_id, command, card_callback.cipher)
        except PermissionError:
            card = None
        if card is not None:
            operation_id, spec = card
            if message == CALENDAR_VERIFIED_REPLY and any(d.startswith("参会人：") for d in spec.details):
                label = "会议日程已创建，已通过钉钉日历回查确认参会人名单。"
            else:
                label = VERIFIED_CARD_LABELS.get(spec.tool, message) if message == CALENDAR_VERIFIED_REPLY else message
            status = sender.update_confirmation_card(
                card_biz_id=str(operation_id),
                card_data=build_resolved_card(spec, status_label=label),
            )
            if status != "FAILED":
                return status, None
    return fallback(principal.actor, *args)


def deliver_one(conn, tenant, installation, sender, *, invite=None, todo_mcp_invite=None, profile_enabled=False,
                calendar_confirmation_cipher=None, calendar_pilot_actor=None,
                todo_confirmation_cipher=None, todo_pilot_actor=None, todo_mcp_actor=None,
                dws_mcp_actors=None, document_pilot=None, oauth=None, calendar_read_actor=None,
                card_callback=None, form_card_enabled=False, group_search_actors=(),
                group_messages_actors=(), ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("delivery requires its own transactions")
    scope = (tenant, installation)
    with conn.transaction():
        expired = conn.execute("""
            WITH stale AS (
                SELECT tenant_id, installation_id, task_id, o.template, t.trace_id
                FROM reply_outbox o JOIN tasks t USING (tenant_id, installation_id, task_id)
                WHERE tenant_id=%s AND installation_id=%s AND delivery_status='SENDING'
                  AND (started_at IS NULL OR started_at < now() - interval '2 minutes')
                FOR UPDATE OF o SKIP LOCKED
            )
            UPDATE reply_outbox o SET delivery_status='UNKNOWN'
            FROM stale s
            WHERE (o.tenant_id,o.installation_id,o.task_id,o.template)=
                  (s.tenant_id,s.installation_id,s.task_id,s.template)
            RETURNING o.task_id, o.template, s.trace_id
        """, scope).fetchall()
        row = conn.execute("""
            SELECT o.task_id, o.template, t.trace_id FROM reply_outbox o
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active AND o.delivery_status='PENDING'
              AND (o.template NOT IN (%s, %s, %s) OR (%s AND (%s::text[] IS NULL OR o.destination_ref=ANY(%s::text[]))))
              AND (o.template<>%s OR (%s AND o.destination_ref=ANY(%s::text[])))
              AND (o.template<>%s OR o.destination_ref=ANY(%s::text[]))
            ORDER BY o.created_at, o.task_id, o.template LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """, (*scope, CALENDAR_CONFIRMATION, BATCH_SELECTION, BATCH_RESULT,
              calendar_confirmation_cipher is not None, actor_list(calendar_pilot_actor), actor_list(calendar_pilot_actor),
              TODO_CONFIRMATION, todo_confirmation_cipher is not None, actor_list(todo_pilot_actor),
              DOCUMENT_REPLY, actor_list(document_pilot.actor) if document_pilot else None)).fetchone()
        if row is not None:
            key = (*scope, *row[:2])
            conn.execute("""
                UPDATE reply_outbox SET delivery_status='SENDING', started_at=clock_timestamp()
                WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
            """, key)
    for task_id, template, trace_id in expired:
        logger.info("reply_send_expired", extra=log_fields(
            "reply_send_expired", task_id=task_id, trace_id=trace_id, template=template, outcome="UNKNOWN",
        ))
    if row is None:
        return False
    started = monotonic()
    # The committed SENDING marker survives a crash in the following transaction.
    pending_card = None
    with conn.transaction():
        target = conn.execute("""
            SELECT o.conversation_kind, o.destination_ref, i.active, o.template FROM reply_outbox o
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
              AND delivery_status='SENDING'
            FOR UPDATE OF o FOR SHARE OF i
        """, key).fetchone()
        if target is None:
            return False
        kind, destination, active, template = target
        status, receipt = "FAILED", None
        if active and template == "help_v1":
            status, receipt = sender.send_help(kind, destination)
        elif active and kind == "private" and template in REQUEST_CONTROL_REPLIES:
            bound = conn.execute("""
                SELECT (
                    SELECT original.task_id FROM tasks original
                    JOIN event_inbox source USING (tenant_id, installation_id, event_key)
                    WHERE (original.tenant_id,original.installation_id,original.task_id)=
                          (t.tenant_id,t.installation_id,t.cancelled_request_id)
                      AND original.status='CANCELLED' AND original.ai_progress_reserved
                      AND source.actor_ref=e.actor_ref AND source.conversation_ref=e.conversation_ref
                      AND source.conversation_kind='private' AND source.command='model_query'
                )
                FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE (t.tenant_id,t.installation_id,t.task_id)=(%s,%s,%s)
                  AND e.actor_ref=%s AND e.command=%s AND e.conversation_kind='private' AND t.status='SUCCEEDED'
            """, (*key[:3], destination, REPLY_COMMANDS[template])).fetchone()
            if bound is not None:
                status, receipt = sender.send_request_cancellation(destination, REQUEST_CONTROL_REPLIES[template])
                if bound[0] is not None:
                    close_cancelled_progress_card(sender, bound[0], ai_card_content_key)
        elif active and kind == "private" and template == "revoked_v1":
            bound = conn.execute("""
                SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.actor_ref=%s
                  AND e.command='revoke' AND e.conversation_kind='private' AND t.status='SUCCEEDED'
            """, (*key[:3], destination)).fetchone()
            if bound is not None:
                status, receipt = sender.send_revocation(destination)
        elif active and kind == "private" and profile_enabled and template.startswith("profile_"):
            status, receipt = sender.send_profile_result(destination, template)
        elif (active and kind == "private" and oauth is not None
              and (template == MESSAGE_TODO_NOTICE or (template == CALENDAR_READ_REPLY
              and (actor_admitted(destination, calendar_read_actor)
                   or actor_admitted(destination, calendar_pilot_actor))))):
            try:
                message = take_calendar_reply(conn, Principal(tenant, installation, destination), row[0], oauth.cipher)
            except PermissionError:
                message = None
            if message is not None:
                status, receipt = sender.send_calendar_read_result(destination, message)
        elif (active and kind == "private" and oauth is not None
              and ((template == TODO_MCP_READ_REPLY and destination == todo_mcp_actor)
                   or (template == TODO_READ_REPLY
                       and (actor_admitted(destination, todo_pilot_actor) or destination == todo_mcp_actor
                            or (dws_mcp_actors is not None and destination in dws_mcp_actors))))):
            try:
                message = take_todo_reply(conn, Principal(tenant, installation, destination), row[0], oauth.cipher,
                                          mcp_bound=template == TODO_MCP_READ_REPLY)
            except PermissionError:
                message = None
            if message is not None:
                status, receipt = sender.send_todo_read_result(destination, message)
        elif (active and kind == "private" and template == CONTACT_READ_REPLY
              and oauth is not None
              and dws_mcp_actors is not None and destination in dws_mcp_actors):
            try:
                message = take_contact_reply(conn, Principal(tenant, installation, destination), row[0], oauth.cipher)
            except PermissionError:
                message = None
            if message is not None:
                status, receipt = sender.send_contact_read_result(destination, message)
        elif active and kind == "private" and template == GROUP_READ_REPLY and oauth is not None:
            try:
                message = take_group_reply(
                    conn, Principal(tenant, installation, destination), row[0], oauth.cipher,
                    directory_allowed=destination in group_search_actors,
                    messages_allowed=destination in group_messages_actors,
                )
            except PermissionError:
                message = None
            if message is not None:
                status, receipt = sender.send_group_read_result(destination, message)
        elif active and kind == "private" and template == DOCUMENT_REPLY and document_pilot is not None:
            if actor_admitted(destination, document_pilot.actor):
                try:
                    message = take_document_reply(conn, Principal(tenant, installation, destination),
                                                  row[0], document_pilot, oauth,
                                                  group_allowed=destination in group_messages_actors,
                                                  directory_allowed=destination in (dws_mcp_actors or ()))
                except PermissionError:
                    message = None
                if message is not None:
                    status, receipt = sender.send_document_reply(destination, message)
        elif active and kind == "private" and template in (CALENDAR_CONFIRMATION, TODO_CONFIRMATION):
            calendar = template == CALENDAR_CONFIRMATION
            cipher = calendar_confirmation_cipher if calendar else todo_confirmation_cipher
            principal = Principal(tenant, installation, destination)
            try:
                entry = take_confirmation_entry(conn, principal, row[0], cipher,
                                                task_command="calendar_write" if calendar else "todo_write")
            except PermissionError:
                entry = None
            if entry is not None:
                operation_id, conversation_ref, plan_hash, raw_message = entry
                parsed = ConfirmationMessage.from_json(raw_message)
                fallback_send = sender.send_calendar_confirmation if calendar else sender.send_todo_confirmation
                if parsed is not None and card_callback is not None:
                    token = register_confirmation_card(
                        conn, principal, operation_id, conversation_ref, plan_hash,
                        parsed, card_callback.cipher,
                    )
                    pending_card = (destination, operation_id, parsed, token, fallback_send)
                else:
                    text = parsed.to_fallback_text() if parsed is not None else raw_message
                    status, receipt = fallback_send(destination, text)
        elif active and kind == "private" and template == BATCH_SELECTION and calendar_confirmation_cipher is not None:
            principal = Principal(tenant, installation, destination)
            try:
                entry = take_batch_selection_card(conn, principal, row[0], calendar_confirmation_cipher)
            except (PermissionError, ValueError):
                entry = None
            if entry is not None:
                batch_id, spec = entry
                if form_card_enabled:
                    status, receipt = sender.send_form_card(
                        destination,
                        out_track_id=str(batch_id),
                        template_id=FORM_CARD_TEMPLATE_ID,
                        card_param_map=build_form_card_params(batch_id, spec),
                    )
                    if status == "FAILED":
                        status, receipt = sender.send_batch_result_text(destination, spec.to_fallback_text())
                else:
                    status, receipt = sender.send_batch_result_text(destination, spec.to_fallback_text())
        elif active and kind == "private" and template == BATCH_RESULT and calendar_confirmation_cipher is not None:
            principal = Principal(tenant, installation, destination)
            try:
                entry = take_batch_result(conn, principal, row[0], calendar_confirmation_cipher)
            except (PermissionError, ValueError):
                entry = None
            if entry is not None:
                batch_id, summary = entry
                if form_card_enabled:
                    first_line = summary.splitlines()[0].rstrip("：:")
                    card_status = sender.update_form_card(
                        out_track_id=str(batch_id),
                        card_param_map=build_form_card_update(
                            card_status="submitted",
                            description=f"{first_line}。",
                            button_text="已完成",
                        ),
                    )
                    if card_status != "FAILED":
                        status, receipt = card_status, None
                    else:
                        status, receipt = sender.send_batch_result_text(destination, summary)
                else:
                    status, receipt = sender.send_batch_result_text(destination, summary)
        elif active and kind == "private" and template == "calendar_verified_v1":
            verified = conn.execute("""
                SELECT 1 FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
                WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                  AND w.actor_ref=%s AND w.status='VERIFIED' AND t.status='SUCCEEDED'
            """, (*key[:3], destination)).fetchone()
            if verified is not None:
                status, receipt = _deliver_write_result(
                    conn, sender, card_callback, Principal(tenant, installation, destination), row[0],
                    "calendar_write", CALENDAR_VERIFIED_REPLY, sender.send_calendar_verified,
                )
        elif active and kind == "private" and template == "todo_verified_v1":
            verified = conn.execute("""
                SELECT 1 FROM write_operations w JOIN tasks t USING (tenant_id, installation_id, task_id)
                JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE w.tenant_id=%s AND w.installation_id=%s AND w.task_id=%s
                  AND w.actor_ref=%s AND e.actor_ref=w.actor_ref AND e.command='todo_write'
                  AND e.conversation_kind='private' AND w.status='VERIFIED' AND t.status='SUCCEEDED'
            """, (*key[:3], destination)).fetchone()
            if verified is not None:
                status, receipt = _deliver_write_result(
                    conn, sender, card_callback, Principal(tenant, installation, destination), row[0],
                    "todo_write", TODO_VERIFIED_REPLY, sender.send_todo_verified,
                )
        elif active and kind == "private" and template in OUTCOMES:
            command, task_status = OUTCOMES[template]
            bound = conn.execute("""
                SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                LEFT JOIN write_operations w USING (tenant_id, installation_id, task_id)
                WHERE t.tenant_id=%s AND t.installation_id=%s AND t.task_id=%s AND e.actor_ref=%s
                  AND e.command=%s AND e.conversation_kind='private' AND t.status=%s
                  AND ((t.status='FAILED' AND w.dispatch_lease IS NULL)
                    OR (t.status='UNKNOWN'
                        AND w.status IN ('DISPATCHED','VERIFYING','UNKNOWN') AND w.dispatch_lease IS NOT NULL))
            """, (*key[:3], destination, command, task_status)).fetchone()
            if bound is not None:
                if command == "calendar_write":
                    message, send = CALENDAR_OUTCOME_REPLIES[template], sender.send_calendar_outcome
                else:
                    message, send = TODO_OUTCOME_REPLIES[template], sender.send_todo_outcome
                status, receipt = _deliver_write_result(
                    conn, sender, card_callback, Principal(tenant, installation, destination), row[0],
                    command, message, send, template,
                )
        elif active and kind == "private" and template == "authorize_v1" and invite is not None:
            try:
                status, receipt = invite(conn, Principal(tenant, installation, destination), row[0])
            except PermissionError:
                # Consumed, expired, revoked or undecryptable state cannot be sent.
                pass
        elif active and kind == "private" and template == TEMPLATE_AUTHORIZE_TODO_MCP and todo_mcp_invite is not None:
            try:
                status, receipt = todo_mcp_invite(conn, Principal(tenant, installation, destination), row[0])
            except PermissionError:
                pass
        if pending_card is None:
            conn.execute("""
                UPDATE reply_outbox SET delivery_status=%s, process_query_key=%s,
                    accepted_at=CASE WHEN %s IN ('ACCEPTED', 'DELIVERED') THEN clock_timestamp() END
                WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
            """, (status, receipt, status, *key))
    if pending_card is not None:
        # confirmation_cards is already committed so immediate button clicks succeed cleanly.
        destination, operation_id, parsed, token, fallback_send = pending_card
        status, receipt = sender.send_confirmation_card(
            destination,
            card_biz_id=str(operation_id),
            card_data=build_pending_card(parsed.spec),
            callback_url=f"{card_callback.callback_url}/{token}",
        )
        if status == "FAILED":
            with conn.transaction():
                delete_confirmation_card(conn, operation_id)
            status, receipt = fallback_send(destination, parsed.to_fallback_text())
        with conn.transaction():
            conn.execute("""
                UPDATE reply_outbox SET delivery_status=%s, process_query_key=%s,
                    accepted_at=CASE WHEN %s IN ('ACCEPTED', 'DELIVERED') THEN clock_timestamp() END
                WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
            """, (status, receipt, status, *key))
    logger.info("reply_send_finished", extra=log_fields(
        "reply_send_finished", task_id=row[0], trace_id=row[2], template=row[1], outcome=status,
        elapsed_ms=int((monotonic() - started) * 1000),
    ))
    return True


def verify_one(conn, tenant, installation, sender):
    """Query an accepted receipt at most three times; never resubmit the message."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("verification requires its own transaction")
    with conn.transaction():
        row = conn.execute("""
            SELECT o.task_id, o.template, o.conversation_kind, o.destination_ref, o.process_query_key, t.trace_id
            FROM reply_outbox o JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active
              AND o.delivery_status='ACCEPTED' AND o.process_query_key IS NOT NULL
              AND o.verification_count < 3 AND o.next_verification_at <= now()
            ORDER BY o.next_verification_at, o.task_id
            LIMIT 1 FOR UPDATE OF o SKIP LOCKED FOR SHARE OF i
        """, (tenant, installation)).fetchone()
        if row is None:
            return False
        confirmed = sender.read_confirmed(*row[2:5])
        conn.execute("""
            UPDATE reply_outbox SET verification_count=verification_count+1,
                next_verification_at=clock_timestamp() + (verification_count+1) * interval '5 minutes',
                delivery_status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
        """, ("DELIVERED" if confirmed else "ACCEPTED", tenant, installation, *row[:2]))
    logger.info("reply_receipt_checked", extra=log_fields(
        "reply_receipt_checked", task_id=row[0], trace_id=row[5], template=row[1],
        outcome="DELIVERED" if confirmed else "ACCEPTED",
    ))
    return True
