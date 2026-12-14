"""Extend batch_selections.kind to support personal todo batch create/complete/update/delete cards."""
from alembic import op
from migrations.branch_checks import sibling_values

revision = "0036_todo_batch_selections"
down_revision = "0035a_group_interaction"
branch_labels = None
depends_on = None

OLD_KINDS = "'calendar_create','calendar_update','calendar_delete','meeting_attendees'"
NEW_KINDS = f"{OLD_KINDS},'todo_create','todo_complete','todo_update','todo_delete'"


def upgrade():
    extra_kind = sibling_values("batch_selections", "kind", ['calendar_target'])
    op.execute(f"""
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({NEW_KINDS}{extra_kind}))
    """)


def downgrade():
    extra_kind = sibling_values("batch_selections", "kind", ['calendar_target'])
    op.execute(f"""
        DELETE FROM public.batch_selections
        WHERE kind IN ('todo_create','todo_complete','todo_update','todo_delete');
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({OLD_KINDS}{extra_kind}))
    """)
