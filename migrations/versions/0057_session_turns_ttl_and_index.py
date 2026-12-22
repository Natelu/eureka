"""Extend private session_turns TTL to 60 minutes and add expiry cleanup index."""
from alembic import op

revision = "0057_session_turns_ttl_and_index"
down_revision = "0056_session_turns"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.session_turns
            ALTER COLUMN expires_at SET DEFAULT (clock_timestamp() + interval '60 minutes')
    """)
    op.execute("""
        CREATE INDEX session_turns_expires_idx
            ON eureka_secrets.session_turns (tenant_id, installation_id, expires_at)
    """)


def downgrade():
    op.execute("DROP INDEX eureka_secrets.session_turns_expires_idx")
    op.execute("""
        ALTER TABLE eureka_secrets.session_turns
            ALTER COLUMN expires_at SET DEFAULT (clock_timestamp() + interval '5 minutes')
    """)
