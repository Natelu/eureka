"""Unique reply per completed task, scoped to its originating installation."""
from alembic import op

revision = "0003_reply_outbox"
down_revision = "0002_event_context"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE reply_outbox (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            destination_ref text NOT NULL,
            conversation_kind text NOT NULL CHECK (conversation_kind IN ('private', 'group')),
            template text NOT NULL CHECK (template = 'help_v1'),
            delivery_status text NOT NULL DEFAULT 'PENDING'
                CHECK (delivery_status IN ('PENDING', 'SENDING', 'DELIVERED', 'UNKNOWN', 'FAILED')),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES tasks (tenant_id, installation_id, task_id)
        )
    """)


def downgrade():
    op.drop_table("reply_outbox")
