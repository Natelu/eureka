"""Scoped, resumable issue analysis. No writes or triggers on business tables."""
from alembic import op

revision = "0073_ops_issues"
down_revision = "0072_ops_usage_actors"
branch_labels = depends_on = None

DDL = """
CREATE TABLE IF NOT EXISTS eureka_ops.issue_cursor (
 tenant_id text, installation_id text, pos timestamptz NOT NULL, tie text NOT NULL DEFAULT '',
 heartbeat timestamptz NOT NULL DEFAULT now(), rewind_at timestamptz NOT NULL DEFAULT now(),
 delay int NOT NULL DEFAULT 10, processed bigint NOT NULL DEFAULT 0,
 PRIMARY KEY(tenant_id,installation_id)
);
CREATE TABLE IF NOT EXISTS eureka_ops.issue_pending (
 tenant_id text, installation_id text, task_id uuid, due timestamptz NOT NULL,
 PRIMARY KEY(tenant_id,installation_id,task_id)
);
CREATE INDEX IF NOT EXISTS issue_due ON eureka_ops.issue_pending(tenant_id,installation_id,due);
CREATE TABLE IF NOT EXISTS eureka_ops.issue_hits (
 tenant_id text, installation_id text, fingerprint text, task_id uuid,
 stage text NOT NULL, reason text NOT NULL, component text NOT NULL, severity int NOT NULL,
 occurred timestamptz NOT NULL, build text, user_key text, step int, evidence text NOT NULL,
 PRIMARY KEY(tenant_id,installation_id,fingerprint,task_id)
);
CREATE INDEX IF NOT EXISTS issue_recent ON eureka_ops.issue_hits(tenant_id,installation_id,occurred DESC);
CREATE INDEX IF NOT EXISTS issue_task ON eureka_ops.issue_hits(tenant_id,installation_id,task_id);
CREATE TABLE IF NOT EXISTS eureka_ops.issue_actions (
 tenant_id text, installation_id text, fingerprint text, revision int,
 state text NOT NULL, priority int, operator_name text NOT NULL, note_cipher bytea NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,installation_id,fingerprint,revision)
);
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP TABLE eureka_ops.issue_actions,eureka_ops.issue_hits,"
               "eureka_ops.issue_pending,eureka_ops.issue_cursor")
