"""Extend batch_selections.kind to support personal todo batch create/complete/update/delete cards."""
from alembic import op

revision = "0036_todo_batch_selections"
down_revision = "0035a_group_interaction"
branch_labels = None
depends_on = None

OLD_KINDS = "'calendar_create','calendar_update','calendar_delete','meeting_attendees'"
NEW_KINDS = f"{OLD_KINDS},'todo_create','todo_complete','todo_update','todo_delete'"


def upgrade():
    op.execute(f"""
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({NEW_KINDS}))
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM public.batch_selections
        WHERE kind IN ('todo_create','todo_complete','todo_update','todo_delete');
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({OLD_KINDS}))
    """)
