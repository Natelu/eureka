"""Keep short-lived references to private group search results."""
from alembic import op

revision = "0044_message_context"
down_revision = "0043_cancel_model_query"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE eureka_secrets.message_context (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            credential_ref uuid NOT NULL REFERENCES eureka_secrets.delegated_tokens (credential_ref) ON DELETE CASCADE,
            ciphertext bytea NOT NULL,
            card_accepted_at timestamptz,
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '5 minutes'),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.drop_table("message_context", schema="eureka_secrets")
