"""Separate accepted submissions from verified delivery."""
from alembic import op

revision = "0004_delivery_receipt"
down_revision = "0003_reply_outbox"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_delivery_status_check,
        ADD COLUMN started_at timestamptz,
        ADD COLUMN process_query_key text,
        ADD CHECK (delivery_status IN ('PENDING','SENDING','ACCEPTED','DELIVERED','UNKNOWN','FAILED'))
    """)


def downgrade():
    op.execute("UPDATE reply_outbox SET delivery_status='UNKNOWN' WHERE delivery_status='ACCEPTED'")
    op.execute("""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_delivery_status_check,
        DROP COLUMN started_at, DROP COLUMN process_query_key,
        ADD CHECK (delivery_status IN ('PENDING','SENDING','DELIVERED','UNKNOWN','FAILED'))
    """)
