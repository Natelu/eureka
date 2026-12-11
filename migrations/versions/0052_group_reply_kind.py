"""Record whether an encrypted group reply contains directory or message data."""
from alembic import op

revision = "0052_group_reply_kind"
down_revision = "0051_todo_mcp_reply"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.contact_read_replies ADD COLUMN group_kind text
        CHECK (group_kind IN ('directory','messages'))
    """)


def downgrade():
    op.drop_column("contact_read_replies", "group_kind", schema="eureka_secrets")
