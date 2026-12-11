"""Persist progress-card identity for cancellation of running requests."""
from alembic import op

revision = "0049_active_request_cancel"
down_revision = "0048_meeting_clarification"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.tasks
        ADD COLUMN ai_progress_reserved boolean NOT NULL DEFAULT false,
        ADD COLUMN cancelled_request_id uuid
    """)


def downgrade():
    op.drop_column("tasks", "cancelled_request_id", schema="public")
    op.drop_column("tasks", "ai_progress_reserved", schema="public")
