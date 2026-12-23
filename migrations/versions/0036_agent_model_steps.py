"""Checkpoint short-lived model decisions for E-005."""
from alembic import op

revision = "0036_agent_model_steps"
down_revision = "0035_group_read_reply"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE eureka_secrets.agent_model_steps (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            step_no smallint NOT NULL CHECK (step_no > 0),
            result_ciphertext bytea,
            observation_started boolean NOT NULL DEFAULT false,
            observation_ciphertext bytea,
            PRIMARY KEY (tenant_id, installation_id, task_id, step_no),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES eureka_secrets.model_questions (tenant_id, installation_id, task_id)
                ON DELETE CASCADE
        )
    """)


def downgrade():
    op.drop_table("agent_model_steps", schema="eureka_secrets")
