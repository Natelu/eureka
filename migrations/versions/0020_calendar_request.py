"""Store private calendar proposal input only as short-lived ciphertext."""
from alembic import op

revision = "0020_calendar_request"
down_revision = "0019_expired_write_proposals"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE eureka_secrets.calendar_requests (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29),
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '5 minutes'),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES public.tasks (tenant_id, installation_id, task_id) ON DELETE CASCADE
        )
    """)


def downgrade():
    op.drop_table("calendar_requests", schema="eureka_secrets")
