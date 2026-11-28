"""Persist a one-time confirmation and single dispatch reservation for each write task."""
from alembic import op

revision = "0013_write_confirmations"
down_revision = "0012_installation_runtime_lock"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE write_operations (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            operation_id uuid NOT NULL UNIQUE,
            actor_ref text NOT NULL,
            conversation_ref text NOT NULL,
            credential_ref uuid NOT NULL,
            plan_hash bytea NOT NULL,
            confirmation_hash bytea NOT NULL,
            expires_at timestamptz NOT NULL,
            status text NOT NULL CHECK (status IN ('WAITING', 'CONFIRMED', 'DISPATCHED', 'UNKNOWN')),
            dispatch_lease uuid,
            CHECK ((dispatch_lease IS NOT NULL) = (status IN ('DISPATCHED', 'UNKNOWN'))),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id) REFERENCES tasks
        )
    """)


def downgrade():
    op.drop_table("write_operations")
