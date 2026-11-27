"""Store sealed delegated credentials separately from grant metadata."""
from alembic import op

revision = "0007_grant_secrets"
down_revision = "0006_personal_grants"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE SCHEMA eureka_secrets;
        CREATE TABLE eureka_secrets.delegated_tokens (
            credential_ref uuid PRIMARY KEY REFERENCES public.personal_grants (credential_ref)
                ON DELETE CASCADE,
            sealed_token bytea NOT NULL CHECK (octet_length(sealed_token) >= 29)
        )
    """)


def downgrade():
    op.drop_table("delegated_tokens", schema="eureka_secrets")
    op.execute("DROP SCHEMA eureka_secrets")
