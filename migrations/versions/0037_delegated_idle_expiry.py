"""Give E-004 personal grants a two-hour activity deadline."""
from alembic import op

revision = "0037_delegated_idle_expiry"
down_revision = "0036_todo_batch_selections"
branch_labels = None
depends_on = None


def upgrade():
    # Older grants have no trusted idle deadline and require a fresh authorization.
    op.execute("""
        ALTER TABLE public.personal_grants
        ADD COLUMN idle_expires_at timestamptz NOT NULL DEFAULT '-infinity'
    """)


def downgrade():
    op.drop_column("personal_grants", "idle_expires_at", schema="public")
