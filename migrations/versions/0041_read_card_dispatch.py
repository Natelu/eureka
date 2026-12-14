"""Fence final AI card dispatch across worker replacement."""
from alembic import op

revision = "0041_read_card_dispatch"
down_revision = "0040_outbox_accepted_at"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE tasks ADD COLUMN read_card_dispatched boolean NOT NULL DEFAULT false")


def downgrade():
    op.execute("ALTER TABLE tasks DROP COLUMN read_card_dispatched")
