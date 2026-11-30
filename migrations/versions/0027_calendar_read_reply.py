"""Stage short-lived private calendar replies."""
from alembic import op

revision = "0027_calendar_read_reply"
down_revision = "0026_oauth_self_revoke"
branch_labels = None
depends_on = None

TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
             "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
             "'document_reply_v1','revoked_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'calendar_read_v1')),
        ADD CONSTRAINT calendar_read_reply_private CHECK (template <> 'calendar_read_v1' OR conversation_kind='private');
        CREATE TABLE eureka_secrets.calendar_read_replies (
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
        DROP TABLE eureka_secrets.calendar_read_replies;
        DELETE FROM reply_outbox WHERE template='calendar_read_v1';
        ALTER TABLE reply_outbox DROP CONSTRAINT calendar_read_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}))
    """)
