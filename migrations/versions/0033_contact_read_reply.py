"""Stage short-lived private contact search replies."""
from alembic import op

revision = "0033_contact_read_reply"
down_revision = "0032_delegated_refresh_tokens"
branch_labels = None
depends_on = None

TEMPLATES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1'"
)


def upgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'contact_read_v1')),
        ADD CONSTRAINT contact_read_reply_private CHECK (template <> 'contact_read_v1' OR conversation_kind='private');
        CREATE TABLE eureka_secrets.contact_read_replies (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            credential_ref uuid,
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29),
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '5 minutes'),
            PRIMARY KEY (tenant_id,installation_id,task_id),
            FOREIGN KEY (tenant_id,installation_id,task_id)
                REFERENCES public.tasks (tenant_id,installation_id,task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.contact_read_replies;
        DELETE FROM reply_outbox WHERE template='contact_read_v1';
        ALTER TABLE reply_outbox DROP CONSTRAINT contact_read_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}))
    """)
