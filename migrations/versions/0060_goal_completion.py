"""Bind successful goal review to a validated model checkpoint."""
from alembic import op

revision = "0060_goal_completion"
down_revision = "0059_agent_goals"
branch_labels = None
depends_on = None


def _states(extra=""):
    op.execute("ALTER TABLE eureka_secrets.agent_goals DROP CONSTRAINT agent_goals_state_check")
    op.execute(f"""
        ALTER TABLE eureka_secrets.agent_goals ADD CONSTRAINT agent_goals_state_check
        CHECK (state IN ('ACTIVE','PAUSED','WAITING_INPUT','INTERRUPTED','PROPOSAL_QUEUED',
                         'WAITING_SELECTION','REVIEW_REQUIRED','BLOCKED','CANCELLED'{extra}))
    """)


def upgrade():
    _states(",'COMPLETED'")
    op.execute("""
        ALTER TABLE eureka_secrets.agent_goals ADD COLUMN review_step integer,
        ADD CHECK (state <> 'COMPLETED' OR (review_step IS NOT NULL AND review_step >= 1))
    """)


def downgrade():
    op.execute("UPDATE eureka_secrets.agent_goals SET state='REVIEW_REQUIRED' WHERE state='COMPLETED'")
    op.execute("ALTER TABLE eureka_secrets.agent_goals DROP COLUMN review_step")
    _states()
