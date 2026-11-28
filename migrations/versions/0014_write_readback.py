"""Separate provider acceptance from verified write completion."""
from alembic import op

revision = "0014_write_readback"
down_revision = "0013_write_confirmations"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE write_operations
          DROP CONSTRAINT write_operations_status_check,
          DROP CONSTRAINT write_operations_check,
          ADD COLUMN receipt text,
          ADD COLUMN verified_at timestamptz,
          ADD CONSTRAINT write_operations_status_check
              CHECK (status IN ('WAITING','CONFIRMED','DISPATCHED','UNKNOWN','VERIFYING','VERIFIED')),
          ADD CONSTRAINT write_operations_dispatch_check
              CHECK ((dispatch_lease IS NOT NULL) = (status IN ('DISPATCHED','UNKNOWN','VERIFYING','VERIFIED'))),
          ADD CONSTRAINT write_operations_receipt_check
              CHECK ((receipt IS NOT NULL) = (status IN ('VERIFYING','VERIFIED'))),
          ADD CONSTRAINT write_operations_verified_check CHECK ((verified_at IS NOT NULL) = (status='VERIFIED'))
    """)


def downgrade():
    op.execute("""
        ALTER TABLE write_operations
          DROP CONSTRAINT write_operations_status_check,
          DROP CONSTRAINT write_operations_dispatch_check,
          DROP CONSTRAINT write_operations_receipt_check,
          DROP CONSTRAINT write_operations_verified_check,
          DROP COLUMN receipt,
          DROP COLUMN verified_at,
          ADD CONSTRAINT write_operations_status_check CHECK (status IN ('WAITING','CONFIRMED','DISPATCHED','UNKNOWN')),
          ADD CONSTRAINT write_operations_check
              CHECK ((dispatch_lease IS NOT NULL) = (status IN ('DISPATCHED','UNKNOWN')))
    """)
