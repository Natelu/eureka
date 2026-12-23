"""Bind a suspended question to at most one continuation, including worker replay."""
from alembic import op
import sqlalchemy as sa

revision = "0058_pending_resume"
down_revision = "0057_session_turns_ttl_and_index"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("meeting_clarifications", sa.Column("resumed_by", sa.UUID()), schema="eureka_secrets")
    op.execute("""
        CREATE INDEX pending_by_grant ON eureka_secrets.meeting_clarifications
            (tenant_id, installation_id, credential_ref, expires_at)
    """)


def downgrade():
    op.drop_index("pending_by_grant", table_name="meeting_clarifications", schema="eureka_secrets")
    op.drop_column("meeting_clarifications", "resumed_by", schema="eureka_secrets")
