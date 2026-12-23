"""Persist content-free model-context peak usage on the original task."""
from alembic import op

revision = "0065_model_context_usage"
down_revision = "0064_legacy_clear_history"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.tasks ADD COLUMN model_context_usage jsonb")


def downgrade():
    op.execute("ALTER TABLE public.tasks DROP COLUMN model_context_usage")
