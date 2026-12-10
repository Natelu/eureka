"""Carry an Agent request trace into its generated write task."""
from alembic import op

revision = "0045_task_trace"
down_revision = "0044_message_context"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.tasks ADD COLUMN trace_id uuid")


def downgrade():
    op.execute("ALTER TABLE public.tasks DROP COLUMN trace_id")
