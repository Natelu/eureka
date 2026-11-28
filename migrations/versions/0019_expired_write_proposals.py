"""Record the terminal expiry of a write proposal that never received approval."""
from alembic import op

revision = "0019_expired_write_proposals"
down_revision = "0018_calendar_confirmation_reply"
branch_labels = None
depends_on = None

PREVIOUS = "'WAITING','CONFIRMED','DISPATCHED','UNKNOWN','VERIFYING','VERIFIED'"


def upgrade():
    op.execute(f"""
        ALTER TABLE write_operations DROP CONSTRAINT write_operations_status_check,
        ADD CONSTRAINT write_operations_status_check CHECK (status IN ({PREVIOUS},'EXPIRED'))
    """)


def downgrade():
    op.execute("UPDATE write_operations SET status='WAITING' WHERE status='EXPIRED'")
    op.execute(f"""
        ALTER TABLE write_operations DROP CONSTRAINT write_operations_status_check,
        ADD CONSTRAINT write_operations_status_check CHECK (status IN ({PREVIOUS}))
    """)
