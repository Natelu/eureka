"""Keep bounded encrypted state while a goal waits for verified write evidence."""
from alembic import op

revision = "0061_goal_continuation"
down_revision = "0060_goal_completion"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE eureka_secrets.agent_goals ADD COLUMN continuation bytea")
    op.execute("""
        CREATE UNIQUE INDEX goal_write_child ON eureka_secrets.agent_goals
            (tenant_id,installation_id,child_task) WHERE child_task IS NOT NULL
    """)


def downgrade():
    op.drop_index("goal_write_child", schema="eureka_secrets")
    op.drop_column("agent_goals", "continuation", schema="eureka_secrets")
