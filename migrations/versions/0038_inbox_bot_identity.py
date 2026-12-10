"""Bind message retrieval to the bot identity observed in the trusted Stream callback."""
from alembic import op

revision = "0038_inbox_bot_identity"
down_revision = "0037_delegated_idle_expiry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.event_inbox ADD COLUMN bot_user_ref text")


def downgrade():
    op.drop_column("event_inbox", "bot_user_ref", schema="public")
