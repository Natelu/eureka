"""Retain conversation visibility and a recognized command for replay."""
from alembic import op

revision = "0002_event_context"
down_revision = "0001_event_inbox"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE event_inbox
        ADD COLUMN conversation_kind text NOT NULL DEFAULT 'unknown'
            CHECK (conversation_kind IN ('unknown', 'private', 'group')),
        ADD COLUMN command text CHECK (command IN ('help'))
    """)


def downgrade():
    op.execute("ALTER TABLE event_inbox DROP COLUMN command, DROP COLUMN conversation_kind")
