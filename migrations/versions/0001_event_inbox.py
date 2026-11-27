"""Persist an incoming event, its task and its queued job in one transaction."""
from alembic import op

revision = "0001_event_inbox"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE installations (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            active boolean NOT NULL DEFAULT false,
            PRIMARY KEY (tenant_id, installation_id)
        )
    """)
    op.execute("""
        CREATE TABLE event_inbox (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            event_key text NOT NULL,
            actor_ref text NOT NULL,
            conversation_ref text NOT NULL,
            received_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, installation_id, event_key),
            FOREIGN KEY (tenant_id, installation_id)
                REFERENCES installations (tenant_id, installation_id)
        )
    """)
    op.execute("""
        CREATE TABLE tasks (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            event_key text NOT NULL,
            status text NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, task_id),
            UNIQUE (tenant_id, installation_id, event_key),
            FOREIGN KEY (tenant_id, installation_id, event_key)
                REFERENCES event_inbox (tenant_id, installation_id, event_key)
        )
    """)
    op.execute("""
        CREATE TABLE jobs (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            available_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES tasks (tenant_id, installation_id, task_id)
        )
    """)


def downgrade():
    for table in ("jobs", "tasks", "event_inbox", "installations"):
        op.drop_table(table)
