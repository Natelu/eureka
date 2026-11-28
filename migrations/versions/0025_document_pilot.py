"""Persist short-lived private document requests and replies."""
from alembic import op

revision = "0025_document_pilot"
down_revision = "0024_todo_private_requests"
branch_labels = None
depends_on = None

COMMANDS = "'help','authorize','self_profile','model_query','calendar_write','todo_write'"
TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
             "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS},'document_search')),
        ADD CONSTRAINT document_search_private CHECK (command <> 'document_search' OR conversation_kind='private');
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'document_reply_v1')),
        ADD CONSTRAINT document_reply_private CHECK (template <> 'document_reply_v1' OR conversation_kind='private');
        CREATE TABLE eureka_secrets.document_payloads (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            reply boolean NOT NULL,
            credential_ref uuid,
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29),
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '5 minutes'),
            PRIMARY KEY (tenant_id,installation_id,task_id,reply),
            CHECK (reply OR credential_ref IS NULL),
            FOREIGN KEY (tenant_id,installation_id,task_id)
                REFERENCES public.tasks (tenant_id,installation_id,task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.document_payloads;
        DELETE FROM reply_outbox WHERE template='document_reply_v1';
        ALTER TABLE reply_outbox DROP CONSTRAINT document_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}));
        ALTER TABLE event_inbox DROP CONSTRAINT document_search_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS}))
    """)
