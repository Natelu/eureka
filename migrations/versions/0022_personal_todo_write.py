"""Allow a private todo write task and its verified result reply."""
from alembic import op

revision = "0022_personal_todo_write"
down_revision = "0021_calendar_outcome_reply"
branch_labels = None
depends_on = None

COMMANDS = "'help','authorize','self_profile','model_query','calendar_write'"
TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS},'todo_write')),
        ADD CONSTRAINT todo_write_private CHECK (command <> 'todo_write' OR conversation_kind='private');
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'todo_verified_v1')),
        ADD CONSTRAINT todo_reply_private CHECK (template <> 'todo_verified_v1' OR conversation_kind='private')
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM reply_outbox WHERE template='todo_verified_v1';
        ALTER TABLE reply_outbox DROP CONSTRAINT todo_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}));
        ALTER TABLE event_inbox DROP CONSTRAINT todo_write_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS}))
    """)
