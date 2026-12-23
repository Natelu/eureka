"""Track cooperative pause requests at durable Agent checkpoints."""
from alembic import op

revision = "0050_checkpoint_pause"
down_revision = "0049_active_request_cancel"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.tasks
        ADD COLUMN pause_requested boolean NOT NULL DEFAULT false,
        ADD COLUMN checkpoint_paused boolean NOT NULL DEFAULT false
    """)


def downgrade():
    op.drop_column("tasks", "checkpoint_paused", schema="public")
    op.drop_column("tasks", "pause_requested", schema="public")
