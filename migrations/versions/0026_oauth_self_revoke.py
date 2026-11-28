"""Admit a private command and acknowledgment for employee self-revocation."""
from alembic import op

revision = "0026_oauth_self_revoke"
down_revision = "0025_document_pilot"
branch_labels = None
depends_on = None

COMMANDS = "'help','authorize','self_profile','model_query','calendar_write','todo_write','document_search'"
TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
             "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1','document_reply_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS},'revoke')),
        ADD CONSTRAINT revoke_command_private CHECK (command <> 'revoke' OR conversation_kind='private');
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'revoked_v1')),
        ADD CONSTRAINT revoke_reply_private CHECK (template <> 'revoked_v1' OR conversation_kind='private')
    """)


def downgrade():
    # Once used, retain revocation audit records and roll back the application only.
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT revoke_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}));
        ALTER TABLE event_inbox DROP CONSTRAINT revoke_command_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS}))
    """)
