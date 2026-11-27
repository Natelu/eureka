"""Persist only short-lived ciphertext for approved model test prompts."""
from alembic import op

revision = "0011_model_questions"
down_revision = "0010_profile_check"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CHECK (command IN ('help', 'authorize', 'self_profile', 'model_query')),
        ADD CONSTRAINT model_question_private
            CHECK (command <> 'model_query' OR conversation_kind = 'private');
        CREATE TABLE eureka_secrets.model_questions (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            ciphertext bytea NOT NULL,
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '5 minutes'),
            dispatched_at timestamptz,
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.execute("""
        ALTER TABLE event_inbox DROP CONSTRAINT model_question_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CHECK (command IN ('help', 'authorize', 'self_profile'))
    """)
    op.drop_table("model_questions", schema="eureka_secrets")
