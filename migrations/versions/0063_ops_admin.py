"""Add isolated operational statistics and regression result storage."""
from alembic import op

revision = "0063_ops_admin"
down_revision = "0062_clear_private_memory"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE SCHEMA eureka_ops;
        CREATE TABLE eureka_ops.events (
            tenant_id text NOT NULL, installation_id text NOT NULL, event_id uuid NOT NULL,
            trace_id uuid NOT NULL, task_id uuid NOT NULL, user_key text,
            kind text NOT NULL, name text NOT NULL, outcome text NOT NULL,
            duration_ms integer, input_tokens bigint, output_tokens bigint,
            details jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, event_id)
        );
        CREATE INDEX events_recent ON eureka_ops.events (tenant_id, installation_id, created_at DESC);
        CREATE INDEX events_trace ON eureka_ops.events (tenant_id, installation_id, trace_id, created_at);
        CREATE TABLE eureka_ops.collector_health (
            tenant_id text NOT NULL, installation_id text NOT NULL, collector_id uuid NOT NULL,
            dropped_events bigint NOT NULL, updated_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, collector_id)
        );
        CREATE TABLE eureka_ops.eval_runs (
            tenant_id text NOT NULL, installation_id text NOT NULL, run_id uuid NOT NULL,
            suite text NOT NULL, baseline text NOT NULL, candidate text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(), summary jsonb NOT NULL, cases jsonb NOT NULL,
            PRIMARY KEY (tenant_id, installation_id, run_id)
        );
        CREATE INDEX eval_runs_recent ON eureka_ops.eval_runs (tenant_id, installation_id, created_at DESC);
    """)


def downgrade():
    op.execute("DROP TABLE eureka_ops.collector_health, eureka_ops.events, eureka_ops.eval_runs")
    op.execute("DROP SCHEMA eureka_ops")
