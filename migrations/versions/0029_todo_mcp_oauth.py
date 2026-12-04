"""Add OAuth 2.1 PKCE state and encrypted grant storage for the Todo MCP channel."""
from alembic import op

revision = "0029_todo_mcp_oauth"
down_revision = "0028_todo_read_reply"
branch_labels = None
depends_on = None

COMMANDS = ("'help','authorize','self_profile','model_query','calendar_write',"
            "'todo_write','document_search','revoke'")
TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
             "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
             "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1'")


def upgrade():
    op.execute(f"""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS},'authorize_todo_mcp')),
        ADD CONSTRAINT authorize_todo_mcp_command_private
            CHECK (command <> 'authorize_todo_mcp' OR conversation_kind='private');
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'authorize_todo_mcp_v1')),
        ADD CONSTRAINT authorize_todo_mcp_reply_private
            CHECK (template <> 'authorize_todo_mcp_v1' OR conversation_kind='private');

        CREATE TABLE public.mcp_oauth_states (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            provider text NOT NULL CHECK (provider IN ('todo_mcp')),
            state_hash bytea NOT NULL PRIMARY KEY CHECK (octet_length(state_hash) = 32),
            actor_ref text NOT NULL,
            task_id uuid NOT NULL,
            redirect_hash bytea NOT NULL CHECK (octet_length(redirect_hash) = 32),
            expires_at timestamptz NOT NULL,
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        );
        CREATE UNIQUE INDEX mcp_oauth_states_task_idx
            ON public.mcp_oauth_states (tenant_id, installation_id, provider, task_id);

        CREATE TABLE eureka_secrets.mcp_oauth_pending (
            state_hash bytea PRIMARY KEY
                REFERENCES public.mcp_oauth_states (state_hash) ON DELETE CASCADE,
            sealed_state bytea NOT NULL CHECK (octet_length(sealed_state) >= 29),
            sealed_verifier bytea NOT NULL CHECK (octet_length(sealed_verifier) >= 29)
        );

        CREATE TABLE public.mcp_grants (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            actor_ref text NOT NULL,
            provider text NOT NULL CHECK (provider IN ('todo_mcp')),
            credential_ref uuid NOT NULL UNIQUE,
            expires_at timestamptz NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, installation_id, actor_ref, provider),
            FOREIGN KEY (tenant_id, installation_id)
                REFERENCES public.installations (tenant_id, installation_id)
        );

        CREATE TABLE eureka_secrets.mcp_tokens (
            credential_ref uuid PRIMARY KEY
                REFERENCES public.mcp_grants (credential_ref) ON DELETE CASCADE,
            sealed_access_token bytea NOT NULL CHECK (octet_length(sealed_access_token) >= 29),
            sealed_refresh_token bytea CHECK (sealed_refresh_token IS NULL OR octet_length(sealed_refresh_token) >= 29)
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.mcp_tokens;
        DROP TABLE public.mcp_grants;
        DROP TABLE eureka_secrets.mcp_oauth_pending;
        DROP TABLE public.mcp_oauth_states;
        DELETE FROM reply_outbox WHERE template='authorize_todo_mcp_v1';
        ALTER TABLE reply_outbox DROP CONSTRAINT authorize_todo_mcp_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}));
        DELETE FROM event_inbox WHERE command='authorize_todo_mcp';
        ALTER TABLE event_inbox DROP CONSTRAINT authorize_todo_mcp_command_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS}))
    """)
