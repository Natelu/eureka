"""Persist the send intent before attempting a non-idempotent robot reply."""
from psycopg.pq import TransactionStatus

from eureka.tasks.batch_selection import TEMPLATE_RESULT as BATCH_RESULT, TEMPLATE_SELECTION as BATCH_SELECTION
from eureka.tasks.calendar_confirmation import TEMPLATE as CALENDAR_CONFIRMATION
from eureka.tasks.confirmation_card import build_pending_card, delete_confirmation_card
from eureka.tasks.delivery_handlers import FAILED, DeliveryContext, DeliveryResult, PendingCard, dispatch_delivery
from eureka.tasks.document_jobs import TEMPLATE as DOCUMENT_REPLY
from eureka.tasks.todo_confirmation import TEMPLATE as TODO_CONFIRMATION


def deliver_one(conn, tenant, installation, sender, *, invite=None, todo_mcp_invite=None, profile_enabled=False,
                calendar_confirmation_cipher=None, calendar_pilot_actor=None,
                todo_confirmation_cipher=None, todo_pilot_actor=None, todo_mcp_actor=None,
                dws_mcp_actors=None, document_pilot=None, oauth=None, calendar_read_actor=None,
                card_callback=None, form_card_enabled=False, group_search_actors=(),
                group_messages_actors=(), doc_search_actors=(), doc_batch_cipher=None,
                group_cipher=None, public_groups=()):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("delivery requires its own transactions")
    scope = (tenant, installation)
    doc_batch_actor_list = sorted(doc_search_actors) if doc_search_actors else []
    with conn.transaction():
        conn.execute("""
            UPDATE reply_outbox SET delivery_status='UNKNOWN'
            WHERE tenant_id=%s AND installation_id=%s AND delivery_status='SENDING'
              AND (started_at IS NULL OR started_at < now() - interval '2 minutes')
        """, scope)
        row = conn.execute("""
            SELECT o.task_id, o.template FROM reply_outbox o
            JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active AND o.delivery_status='PENDING'
              AND (o.template <> %s OR (%s AND (%s::text IS NULL OR o.destination_ref=%s)))
              AND (o.template NOT IN (%s, %s)
                   OR (%s AND (%s::text IS NULL OR o.destination_ref=%s))
                   OR (%s AND o.destination_ref=%s)
                   OR (%s AND o.destination_ref = ANY(%s)))
              AND (o.template<>%s OR (%s AND o.destination_ref=%s))
              AND (o.template<>%s OR o.destination_ref=%s)
            ORDER BY o.created_at, o.task_id, o.template LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """, (*scope, CALENDAR_CONFIRMATION,
              calendar_confirmation_cipher is not None, calendar_pilot_actor, calendar_pilot_actor,
              BATCH_SELECTION, BATCH_RESULT,
              calendar_confirmation_cipher is not None, calendar_pilot_actor, calendar_pilot_actor,
              todo_confirmation_cipher is not None, todo_pilot_actor,
              doc_batch_cipher is not None and bool(doc_batch_actor_list), doc_batch_actor_list,
              TODO_CONFIRMATION, todo_confirmation_cipher is not None, todo_pilot_actor,
              DOCUMENT_REPLY, document_pilot.actor if document_pilot else None)).fetchone()
        if row is None:
            return False
        key = (*scope, *row)
        conn.execute("""
            UPDATE reply_outbox SET delivery_status='SENDING', started_at=clock_timestamp()
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
        """, key)
    # The committed SENDING marker survives a crash in the following transaction.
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
        result: DeliveryResult | PendingCard = FAILED
        if active:
            result = dispatch_delivery(DeliveryContext(
                conn=conn, sender=sender, tenant=tenant, installation=installation,
                task_id=row[0], template=template, kind=kind, destination=destination,
                invite=invite, todo_mcp_invite=todo_mcp_invite, profile_enabled=profile_enabled,
                calendar_confirmation_cipher=calendar_confirmation_cipher, calendar_pilot_actor=calendar_pilot_actor,
                todo_confirmation_cipher=todo_confirmation_cipher, todo_pilot_actor=todo_pilot_actor,
                todo_mcp_actor=todo_mcp_actor, dws_mcp_actors=dws_mcp_actors,
                document_pilot=document_pilot, oauth=oauth, calendar_read_actor=calendar_read_actor,
                card_callback=card_callback, form_card_enabled=form_card_enabled, group_search_actors=group_search_actors,
                group_messages_actors=group_messages_actors, doc_search_actors=doc_search_actors,
                doc_batch_cipher=doc_batch_cipher,
                group_cipher=group_cipher, public_groups=public_groups,
            ))
        if not isinstance(result, PendingCard):
            _record_delivery(conn, key, result)
            return True

    # Commit confirmation_cards before sending so immediate button clicks can resolve the card.
    status, receipt = sender.send_confirmation_card(
        result.destination, card_biz_id=str(result.operation_id),
        card_data=build_pending_card(result.message.spec), callback_url=result.callback_url,
    )
    if status == "FAILED":
        with conn.transaction():
            delete_confirmation_card(conn, result.operation_id)
        status, receipt = result.fallback_send(result.destination, result.message.to_fallback_text())
    with conn.transaction():
        _record_delivery(conn, key, (status, receipt))
    return True


def _record_delivery(conn, key, result):
    conn.execute("""
        UPDATE reply_outbox SET delivery_status=%s, process_query_key=%s
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
    """, (*result, *key))


def verify_one(conn, tenant, installation, sender):
    """Query an accepted receipt at most three times; never resubmit the message."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("verification requires its own transaction")
    with conn.transaction():
        row = conn.execute("""
            SELECT o.task_id, o.template, o.conversation_kind, o.destination_ref, o.process_query_key
            FROM reply_outbox o JOIN installations i USING (tenant_id, installation_id)
            WHERE tenant_id=%s AND installation_id=%s AND i.active
              AND o.delivery_status='ACCEPTED' AND o.process_query_key IS NOT NULL
              AND o.verification_count < 3 AND o.next_verification_at <= now()
            ORDER BY o.next_verification_at, o.task_id
            LIMIT 1 FOR UPDATE OF o SKIP LOCKED FOR SHARE OF i
        """, (tenant, installation)).fetchone()
        if row is None:
            return False
        confirmed = sender.read_confirmed(*row[2:])
        conn.execute("""
            UPDATE reply_outbox SET verification_count=verification_count+1,
                next_verification_at=clock_timestamp() + (verification_count+1) * interval '5 minutes',
                delivery_status=%s WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND template=%s
        """, ("DELIVERED" if confirmed else "ACCEPTED", tenant, installation, *row[:2]))
        return True
