"""One-time task-bound authorization and scoped opaque credential references."""
from alembic import op

revision = "0006_personal_grants"
down_revision = "0005_receipt_checks"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE oauth_states (
            state_hash bytea PRIMARY KEY,
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            actor_ref text NOT NULL,
            redirect_hash bytea NOT NULL,
            expires_at timestamptz NOT NULL,
            UNIQUE (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES tasks (tenant_id, installation_id, task_id)
        )
    """)
    op.execute("""
        CREATE TABLE personal_grants (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            actor_ref text NOT NULL,
            credential_ref uuid NOT NULL UNIQUE,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, actor_ref),
            FOREIGN KEY (tenant_id, installation_id) REFERENCES installations
        )
    """)


def downgrade():
    op.drop_table("oauth_states")
    op.drop_table("personal_grants")
