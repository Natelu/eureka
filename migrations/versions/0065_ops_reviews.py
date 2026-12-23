"""Append-only shared task reviews. Can be staged before a business release."""
from alembic import op

revision = "0065_ops_reviews"
down_revision = "0064_ops_traces"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE IF NOT EXISTS eureka_ops.reviews (
    tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    operator_name text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    rating jsonb NOT NULL, note_cipher bytea NOT NULL,
    PRIMARY KEY (tenant_id, installation_id, task_id, revision)
);
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP TABLE eureka_ops.reviews")
