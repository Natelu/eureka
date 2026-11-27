"""Add expiring ownership to existing jobs without modifying queued tasks."""
from alembic import op

revision = "0009_job_leases"
down_revision = "0008_authorization_replies"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE jobs ADD COLUMN lease_token uuid,
        ADD COLUMN lease_until timestamptz,
        ADD CONSTRAINT paired_job_lease CHECK ((lease_token IS NULL) = (lease_until IS NULL))
    """)


def downgrade():
    # A rollback must not resurrect an old worker's ownership.
    op.execute("""
        UPDATE tasks SET status='QUEUED' WHERE status='RUNNING'
        AND EXISTS (SELECT 1 FROM jobs j
                    WHERE (j.tenant_id,j.installation_id,j.task_id)
                        = (tasks.tenant_id,tasks.installation_id,tasks.task_id)
                      AND j.lease_token IS NOT NULL)
    """)
    op.execute("ALTER TABLE jobs DROP CONSTRAINT paired_job_lease, DROP COLUMN lease_until, DROP COLUMN lease_token")
