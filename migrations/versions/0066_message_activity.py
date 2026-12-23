"""Isolated best-effort projection for private human-message activity stickers."""
from alembic import op

revision = "0066_message_activity"
down_revision = "0065_model_context_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE public.message_activity (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            phase text NOT NULL DEFAULT 'received',
            item_count integer,
            last_label text,
            frame integer NOT NULL DEFAULT 0,
            next_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            claim_token uuid,
            claim_until timestamptz,
            done boolean NOT NULL DEFAULT false,
            disabled boolean NOT NULL DEFAULT false,
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX message_activity_due ON public.message_activity (tenant_id, installation_id, next_at) WHERE NOT done")


def downgrade():
    op.execute("DROP TABLE public.message_activity")
