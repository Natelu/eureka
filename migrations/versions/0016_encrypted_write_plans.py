"""Keep short-lived write plans available for a replacement worker."""
from alembic import op

revision = "0016_encrypted_write_plans"
down_revision = "0015_calendar_result_reply"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE eureka_secrets.write_plans (
            operation_id uuid PRIMARY KEY REFERENCES public.write_operations (operation_id) ON DELETE CASCADE,
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29),
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '30 minutes')
        )
    """)


def downgrade():
    op.drop_table("write_plans", schema="eureka_secrets")
