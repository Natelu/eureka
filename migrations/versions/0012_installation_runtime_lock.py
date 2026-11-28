"""Allow row locks without granting updates to installation identity or status."""
from alembic import op

revision = "0012_installation_runtime_lock"
down_revision = "0011_model_questions"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE public.installations ADD COLUMN lock_marker boolean NOT NULL DEFAULT false
            CONSTRAINT installations_lock_marker_fixed CHECK (NOT lock_marker)
    """)


def downgrade():
    op.drop_column("installations", "lock_marker", schema="public")
