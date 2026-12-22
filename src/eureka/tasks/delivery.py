"""Persist the send intent before attempting a non-idempotent robot reply."""
import logging
from time import monotonic

from psycopg.pq import TransactionStatus

from eureka.agent.telemetry import log_fields
from eureka.ops import detail
from eureka.identity.admission import INSTALLATION, actor_list
from eureka.tasks.leases import EARLIER_PRIVATE_REPLY
from eureka.tasks.ai_card_stream import DEFAULT_AI_CARD_CONTENT_KEY, close_cancelled_progress_card
from eureka.tasks.batch_selection import TEMPLATE_RESULT as BATCH_RESULT, TEMPLATE_SELECTION as BATCH_SELECTION
from eureka.tasks.calendar_confirmation import TEMPLATE as CALENDAR_CONFIRMATION
from eureka.tasks.confirmation_card import build_pending_card, delete_confirmation_card
from eureka.tasks.delivery_handlers import DeliveryContext, PendingCard, dispatch_delivery
from eureka.tasks import memory_clear
from eureka.tasks.request_cancellation import REPLIES as REQUEST_CONTROL_REPLIES, REPLY_COMMANDS
from eureka.tasks.todo_confirmation import TEMPLATE as TODO_CONFIRMATION


logger = logging.getLogger(__name__)


def deliver_one(conn, tenant, installation, sender, *, invite=None, todo_mcp_invite=None, profile_enabled=False,
                calendar_confirmation_cipher=None, calendar_pilot_actor=None,
                todo_confirmation_cipher=None, todo_pilot_actor=None, todo_mcp_actor=None,
                dws_mcp_actors=None, oauth=None, calendar_read_actor=None,
                card_callback=None, form_card_enabled=False, group_search_actors=(),
                group_messages_actors=(), doc_search_actors=(), doc_batch_cipher=None,
                group_cipher=None, public_groups=(), ai_card_content_key=DEFAULT_AI_CARD_CONTENT_KEY,
                question_card_cipher=None):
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
        row = conn.execute(f"""
            SELECT o.task_id, o.template, t.trace_id, e.actor_ref, e.conversation_ref,
                   e.conversation_kind, e.command, e.event_key FROM reply_outbox o
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN installations i USING (tenant_id, installation_id)
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            WHERE tenant_id=%s AND installation_id=%s AND i.active AND o.delivery_status='PENDING'
              AND (e.command IS DISTINCT FROM 'model_query' OR NOT {EARLIER_PRIVATE_REPLY})
              AND (o.template <> %s OR (%s AND (%s::text[] IS NULL OR o.destination_ref=ANY(%s::text[]))))
              AND (o.template NOT IN (%s, %s)
                   OR (%s AND (%s::text[] IS NULL OR o.destination_ref=ANY(%s::text[])))
                   OR (%s AND (%s OR o.destination_ref=ANY(%s::text[])))
                   OR (%s AND (%s OR o.destination_ref = ANY(%s::text[]))))
              AND (o.template<>%s OR (%s AND (%s OR o.destination_ref=ANY(%s::text[]))))
            ORDER BY o.created_at, o.task_id, o.template LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """, (*scope, CALENDAR_CONFIRMATION,
              calendar_confirmation_cipher is not None, actor_list(calendar_pilot_actor), actor_list(calendar_pilot_actor),
              BATCH_SELECTION, BATCH_RESULT,
              calendar_confirmation_cipher is not None, actor_list(calendar_pilot_actor), actor_list(calendar_pilot_actor),
              todo_confirmation_cipher is not None, todo_pilot_actor is INSTALLATION, actor_list(todo_pilot_actor),
              doc_batch_cipher is not None, doc_search_actors is INSTALLATION, actor_list(doc_search_actors),
              TODO_CONFIRMATION, todo_confirmation_cipher is not None, todo_pilot_actor is INSTALLATION, actor_list(todo_pilot_actor))).fetchone()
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
        if active and kind == "private" and template in REQUEST_CONTROL_REPLIES:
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
        elif active and kind == "private" and template == memory_clear.TEMPLATE:
            bound = conn.execute("""
                SELECT 1 FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
                WHERE (t.tenant_id,t.installation_id,t.task_id)=(%s,%s,%s)
                  AND e.actor_ref=%s AND e.command=%s AND e.conversation_kind='private' AND t.status='SUCCEEDED'
            """, (*key[:3], destination, memory_clear.COMMAND)).fetchone()
            if bound is not None:
                status, receipt = sender.send_memory_cleared(destination, memory_clear.MESSAGE)
        elif active:
            ctx = DeliveryContext(
                conn=conn, sender=sender, tenant=tenant, installation=installation,
                task_id=row[0], template=template, kind=kind, destination=destination,
                invite=invite, todo_mcp_invite=todo_mcp_invite, profile_enabled=profile_enabled,
                calendar_confirmation_cipher=calendar_confirmation_cipher, calendar_pilot_actor=calendar_pilot_actor,
                todo_confirmation_cipher=todo_confirmation_cipher, todo_pilot_actor=todo_pilot_actor,
                todo_mcp_actor=todo_mcp_actor, dws_mcp_actors=dws_mcp_actors,
                oauth=oauth, calendar_read_actor=calendar_read_actor,
                card_callback=card_callback, form_card_enabled=form_card_enabled, group_search_actors=group_search_actors,
                group_messages_actors=group_messages_actors, doc_search_actors=doc_search_actors,
                doc_batch_cipher=doc_batch_cipher,
                group_cipher=group_cipher, public_groups=public_groups, question_card_cipher=question_card_cipher,
            )
            binding = None
            if (row[6] in ("model_query", "group_interaction")
                    and ((kind == "private" and row[3] == destination)
                         or (kind == "group" and row[4] == destination))):
                binding = detail.target(*scope, row[0], row[3], row[4], row[5])
            with detail.delivery(binding):
                result = dispatch_delivery(ctx)
            if isinstance(result, PendingCard):
                pending_card = result
            else:
                status, receipt = result
        if pending_card is None:
            conn.execute("""
                UPDATE reply_outbox SET delivery_status=%s, process_query_key=%s,
                    accepted_at=CASE WHEN %s IN ('ACCEPTED', 'DELIVERED') THEN clock_timestamp() END
                WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
            """, (status, receipt, status, *key))
    if pending_card is not None:
        # confirmation_cards is already committed so immediate button clicks succeed cleanly.
        with detail.delivery(binding):
            status, receipt = sender.send_confirmation_card(
                pending_card.destination, card_biz_id=str(pending_card.operation_id),
                card_data=build_pending_card(pending_card.message.spec), callback_url=pending_card.callback_url,
            )
        if status == "FAILED":
            with conn.transaction():
                delete_confirmation_card(conn, pending_card.operation_id)
            with detail.delivery(binding):
                status, receipt = pending_card.fallback_send(pending_card.destination, pending_card.message.to_fallback_text())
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
    if (row[6] == "model_query" and status in ("ACCEPTED", "DELIVERED")
            and row[4] and row[7] and ":" not in row[7]
            and callable(getattr(sender, "mark_completed", None))):
        try:
            sender.mark_completed(row[4], row[7])
        except Exception:
            pass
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
