"""Keep short-lived meeting requests while the requester supplies a start time."""
from alembic import op

revision = "0048_meeting_clarification"
down_revision = "0047_document_context"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE eureka_secrets.meeting_clarifications (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            credential_ref uuid NOT NULL REFERENCES eureka_secrets.delegated_tokens (credential_ref) ON DELETE CASCADE,
            ciphertext bytea NOT NULL,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.drop_table("meeting_clarifications", schema="eureka_secrets")
