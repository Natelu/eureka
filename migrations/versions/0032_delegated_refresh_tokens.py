"""Store optional encrypted refresh tokens alongside E-004 delegated access tokens."""
from alembic import op

revision = "0032_delegated_refresh_tokens"
down_revision = "0031_batch_selections"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.delegated_tokens
        ADD COLUMN sealed_refresh_token bytea
            CHECK (sealed_refresh_token IS NULL OR octet_length(sealed_refresh_token) >= 29)
    """)


def downgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.delegated_tokens
        DROP COLUMN sealed_refresh_token
    """)
