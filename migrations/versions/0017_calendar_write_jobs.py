"""Admit private calendar jobs and track bounded verification attempts."""
from alembic import op

revision = "0017_calendar_write_jobs"
down_revision = "0016_encrypted_write_plans"
branch_labels = None
depends_on = None

BASE_COMMANDS = "'help', 'authorize', 'self_profile', 'model_query'"


def upgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({BASE_COMMANDS}, 'calendar_write')),
        ADD CONSTRAINT calendar_write_private CHECK (command <> 'calendar_write' OR conversation_kind='private');
        ALTER TABLE write_operations ADD COLUMN readback_attempts integer NOT NULL DEFAULT 0
            CHECK (readback_attempts BETWEEN 0 AND 3)
    """)


def downgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT calendar_write_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({BASE_COMMANDS}));
        ALTER TABLE write_operations DROP COLUMN readback_attempts
    """)
