"""Record when the provider first accepted a private response."""
from alembic import op

revision = "0040_outbox_accepted_at"
down_revision = "0039_read_card_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE reply_outbox ADD COLUMN accepted_at timestamptz")


def downgrade():
    op.execute("ALTER TABLE reply_outbox DROP COLUMN accepted_at")
