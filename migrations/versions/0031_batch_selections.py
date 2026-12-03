"""Add reusable multi-select batch confirmation cards and encrypted payload storage."""
from alembic import op

revision = "0031_batch_selections"
down_revision = "0030_confirmation_cards"
branch_labels = None
depends_on = None

COMMANDS = ("'help','authorize','self_profile','model_query','calendar_write',"
            "'todo_write','document_search','revoke','authorize_todo_mcp'")
TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
             "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
             "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS},'calendar_batch')),
        ADD CONSTRAINT calendar_batch_command_private
            CHECK (command <> 'calendar_batch' OR conversation_kind='private');

        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'batch_selection_v1','batch_result_v1')),
        ADD CONSTRAINT batch_selection_reply_private
            CHECK (template <> 'batch_selection_v1' OR conversation_kind='private'),
        ADD CONSTRAINT batch_result_reply_private
            CHECK (template <> 'batch_result_v1' OR conversation_kind='private');

        DROP INDEX reply_outbox_terminal_unique;
        CREATE UNIQUE INDEX reply_outbox_terminal_unique ON reply_outbox (tenant_id, installation_id, task_id)
            WHERE template NOT IN ('calendar_confirmation_v1','todo_confirmation_v1','batch_selection_v1');

        CREATE TABLE public.batch_selections (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            batch_id uuid NOT NULL UNIQUE,
            actor_ref text NOT NULL,
            conversation_ref text NOT NULL,
            credential_ref uuid NOT NULL,
            kind text NOT NULL CHECK (kind IN ('calendar_create','calendar_update','calendar_delete')),
            status text NOT NULL CHECK (status IN ('WAITING','CONFIRMED','RUNNING','DONE','CANCELLED','EXPIRED')),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        );

        CREATE TABLE eureka_secrets.batch_selection_payloads (
            batch_id uuid PRIMARY KEY
                REFERENCES public.batch_selections (batch_id) ON DELETE CASCADE,
            sealed_items bytea NOT NULL CHECK (octet_length(sealed_items) >= 29),
            sealed_selected bytea CHECK (sealed_selected IS NULL OR octet_length(sealed_selected) >= 29),
            sealed_result bytea CHECK (sealed_result IS NULL OR octet_length(sealed_result) >= 29),
            expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '15 minutes'
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.batch_selection_payloads;
        DROP TABLE public.batch_selections;
        DELETE FROM reply_outbox WHERE template IN ('batch_selection_v1','batch_result_v1');
        DROP INDEX reply_outbox_terminal_unique;
        CREATE UNIQUE INDEX reply_outbox_terminal_unique ON reply_outbox (tenant_id, installation_id, task_id)
            WHERE template NOT IN ('calendar_confirmation_v1','todo_confirmation_v1');
        ALTER TABLE reply_outbox DROP CONSTRAINT batch_result_reply_private,
        DROP CONSTRAINT batch_selection_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}));
        DELETE FROM event_inbox WHERE command='calendar_batch';
        ALTER TABLE event_inbox DROP CONSTRAINT calendar_batch_command_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS}))
    """)
