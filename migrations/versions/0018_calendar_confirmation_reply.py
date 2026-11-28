"""Queue a private confirmation and a separate verified calendar result."""
from alembic import op

revision = "0018_calendar_confirmation_reply"
down_revision = "0017_calendar_write_jobs"
branch_labels = None
depends_on = None

BASE_TEMPLATES = ("'help_v1', 'authorize_v1', 'profile_ok_v1', 'profile_denied_v1', "
                  "'profile_unavailable_v1', 'calendar_verified_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_pkey,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD PRIMARY KEY (tenant_id, installation_id, task_id, template),
        ADD CONSTRAINT reply_outbox_template_check
            CHECK (template IN ({BASE_TEMPLATES}, 'calendar_confirmation_v1')),
        ADD CONSTRAINT calendar_confirmation_private
            CHECK (template <> 'calendar_confirmation_v1' OR conversation_kind='private');
        CREATE UNIQUE INDEX reply_outbox_terminal_unique
            ON reply_outbox (tenant_id, installation_id, task_id)
            WHERE template <> 'calendar_confirmation_v1';
        CREATE TABLE eureka_secrets.calendar_confirmation_messages (
            operation_id uuid PRIMARY KEY
                REFERENCES eureka_secrets.write_plans (operation_id) ON DELETE CASCADE,
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29)
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.calendar_confirmation_messages;
        DELETE FROM reply_outbox WHERE template='calendar_confirmation_v1';
        DROP INDEX reply_outbox_terminal_unique;
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_pkey,
        DROP CONSTRAINT reply_outbox_template_check,
        DROP CONSTRAINT calendar_confirmation_private,
        ADD PRIMARY KEY (tenant_id, installation_id, task_id),
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({BASE_TEMPLATES}))
    """)
