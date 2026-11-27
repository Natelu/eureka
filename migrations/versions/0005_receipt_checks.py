"""Bound read-only verification of accepted messages."""
from alembic import op

revision = "0005_receipt_checks"
down_revision = "0004_delivery_receipt"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE reply_outbox ADD COLUMN verification_count integer NOT NULL DEFAULT 0,
        ADD COLUMN next_verification_at timestamptz NOT NULL DEFAULT now()
    """)


def downgrade():
    op.execute("ALTER TABLE reply_outbox DROP COLUMN verification_count, DROP COLUMN next_verification_at")
