"""Permit a calendar target selection before final write confirmation."""
from alembic import op

revision = "0037_calendar_target_selection"
down_revision = "0036_agent_model_steps"
branch_labels = None
depends_on = None

OLD_KINDS = "'calendar_create','calendar_update','calendar_delete','meeting_attendees'"


def upgrade():
    op.execute(f"""
        ALTER TABLE public.batch_selections DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({OLD_KINDS},'calendar_target'))
    """)


def downgrade():
    op.execute("DELETE FROM public.batch_selections WHERE kind='calendar_target'")
    op.execute(f"""
        ALTER TABLE public.batch_selections DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({OLD_KINDS}))
    """)
