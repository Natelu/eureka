"""Extend batch_selections.kind to support interactive document disambiguation cards."""
from alembic import op

revision = "0039_doc_read_batch_selection"
down_revision = "0038_inbox_bot_identity"
branch_labels = None
depends_on = None

OLD_KINDS = (
    "'calendar_create','calendar_update','calendar_delete','meeting_attendees',"
    "'todo_create','todo_complete','todo_update','todo_delete'"
)
NEW_KINDS = f"{OLD_KINDS},'doc_read'"


def upgrade():
    op.execute(f"""
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({NEW_KINDS}))
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM public.batch_selections
        WHERE kind = 'doc_read';
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({OLD_KINDS}))
    """)
