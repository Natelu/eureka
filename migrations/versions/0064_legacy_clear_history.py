"""Restore historical private clear events and their original delivery records."""
from alembic import op

revision = "0064_legacy_clear_history"
down_revision = "0063_ops_admin"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    staged = connection.exec_driver_sql("""
        SELECT to_regclass('pg_temp.eureka_legacy_clear_events') IS NOT NULL
    """).scalar_one()
    if not staged:
        return
    op.execute("""
        UPDATE public.event_inbox AS event
        SET command = 'clear_private_memory'
        FROM pg_temp.eureka_legacy_clear_events AS old
        WHERE (event.tenant_id, event.installation_id, event.event_key) =
              (old.tenant_id, old.installation_id, old.event_key);

        INSERT INTO public.reply_outbox (
            tenant_id, installation_id, task_id, destination_ref, conversation_kind,
            template, delivery_status, created_at, started_at, process_query_key,
            verification_count, next_verification_at, accepted_at
        )
        SELECT tenant_id, installation_id, task_id, destination_ref, conversation_kind,
               template, delivery_status, created_at, started_at, process_query_key,
               verification_count, next_verification_at, accepted_at
        FROM pg_temp.eureka_legacy_clear_replies;
    """)


def downgrade():
    # The preceding unified schema already supports these historical records.
    pass
