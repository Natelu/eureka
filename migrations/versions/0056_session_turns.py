"""Short-lived private read projections, ordered by the trusted inbox."""
from alembic import op

revision = "0056_session_turns"
down_revision = "0055_composed_reply_kinds"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE INDEX private_query_order ON event_inbox
            (tenant_id, installation_id, actor_ref, conversation_ref, received_at DESC)
            WHERE command='model_query' AND conversation_kind='private'
    """)
    op.execute("""
        CREATE TABLE eureka_secrets.session_turns (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            credential_ref uuid NOT NULL REFERENCES eureka_secrets.delegated_tokens ON DELETE CASCADE,
            ciphertext bytea NOT NULL,
            card_accepted_at timestamptz,
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '5 minutes'),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.drop_table("session_turns", schema="eureka_secrets")
    op.drop_index("private_query_order", table_name="event_inbox")
