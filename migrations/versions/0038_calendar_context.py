"""Persist short-lived, private calendar result references by query task."""
from alembic import op

revision = "0038_calendar_context"
down_revision = "0037_calendar_target_selection"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.agent_model_steps ADD COLUMN calendar_context_task_id uuid;
        CREATE TABLE eureka_secrets.calendar_context (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            credential_ref uuid NOT NULL,
            ciphertext bytea NOT NULL,
            stored_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '5 minutes'),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.drop_table("calendar_context", schema="eureka_secrets")
    op.drop_column("agent_model_steps", "calendar_context_task_id", schema="eureka_secrets")
