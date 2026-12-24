"""Independent OA quality and synthetic benchmark records."""
from alembic import op

revision = "0070_ops_benchmark"
down_revision = "0069_merge_ops_heads"
branch_labels = depends_on = None

DDL = """
CREATE TABLE IF NOT EXISTS eureka_ops.releases (
 tenant_id text NOT NULL, installation_id text NOT NULL, build text NOT NULL,
 image text NOT NULL, git_ref text, model text, prompt text, deployed_at timestamptz NOT NULL,
 PRIMARY KEY(tenant_id,installation_id,build,deployed_at)
);
CREATE TABLE IF NOT EXISTS eureka_ops.bench_cases (
 tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
 category text NOT NULL, difficulty text NOT NULL, spec bytea NOT NULL,
 operator_name text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,installation_id,task_id)
);
CREATE TABLE IF NOT EXISTS eureka_ops.bench_scores (
 tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
 target text NOT NULL, judge text NOT NULL, grades jsonb NOT NULL, score numeric NOT NULL,
 blocked boolean NOT NULL, operator_name text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant_id,installation_id,task_id,target,judge),
 FOREIGN KEY(tenant_id,installation_id,task_id) REFERENCES eureka_ops.bench_cases
);
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP TABLE eureka_ops.bench_scores,eureka_ops.bench_cases,eureka_ops.releases")
