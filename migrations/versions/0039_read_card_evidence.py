"""Record complete personal reads accepted through the AI card channel."""
from alembic import op

revision = "0039_read_card_evidence"
down_revision = "0038_calendar_context"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE tasks ADD COLUMN accepted_read_card text
            CHECK (accepted_read_card IN ('calendar', 'todo'))
    """)


def downgrade():
    op.execute("ALTER TABLE tasks DROP COLUMN accepted_read_card")
