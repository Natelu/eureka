"""Persist encrypted personal todo proposals and admit one private preview."""
from alembic import op

revision = "0024_todo_private_requests"
down_revision = "0023_todo_outcome_reply"
branch_labels = None
depends_on = None

BASE = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
        "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
        "'todo_verified_v1','todo_failed_v1','todo_unknown_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({BASE},'todo_confirmation_v1')),
        ADD CONSTRAINT todo_confirmation_private
            CHECK (template <> 'todo_confirmation_v1' OR conversation_kind='private');
        DROP INDEX reply_outbox_terminal_unique;
        CREATE UNIQUE INDEX reply_outbox_terminal_unique ON reply_outbox (tenant_id, installation_id, task_id)
            WHERE template NOT IN ('calendar_confirmation_v1','todo_confirmation_v1');
        CREATE TABLE eureka_secrets.todo_requests (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29),
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '5 minutes'),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.todo_requests;
        DELETE FROM reply_outbox WHERE template='todo_confirmation_v1';
        DROP INDEX reply_outbox_terminal_unique;
        CREATE UNIQUE INDEX reply_outbox_terminal_unique ON reply_outbox (tenant_id, installation_id, task_id)
            WHERE template <> 'calendar_confirmation_v1';
        ALTER TABLE reply_outbox DROP CONSTRAINT todo_confirmation_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({BASE}))
    """)
