"""Short-lived private goals independent of worker turn status."""
from alembic import op

revision = "0059_agent_goals"
down_revision = "0058_pending_resume"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE eureka_secrets.agent_goals (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            goal_id uuid NOT NULL,
            current_task uuid NOT NULL,
            child_task uuid,
            credential_ref uuid NOT NULL REFERENCES eureka_secrets.delegated_tokens ON DELETE CASCADE,
            ciphertext bytea NOT NULL,
            expires_at timestamptz NOT NULL,
            state text NOT NULL CHECK (state IN (
                'ACTIVE','PAUSED','WAITING_INPUT','INTERRUPTED','PROPOSAL_QUEUED',
                'WAITING_SELECTION','REVIEW_REQUIRED','BLOCKED','CANCELLED'
            )),
            PRIMARY KEY (tenant_id, installation_id, goal_id),
            UNIQUE (tenant_id, installation_id, current_task),
            FOREIGN KEY (tenant_id, installation_id, goal_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, installation_id, current_task)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE,
            FOREIGN KEY (tenant_id, installation_id, child_task)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX goal_expiry ON eureka_secrets.agent_goals (tenant_id, installation_id, expires_at)")


def downgrade():
    op.drop_table("agent_goals", schema="eureka_secrets")
