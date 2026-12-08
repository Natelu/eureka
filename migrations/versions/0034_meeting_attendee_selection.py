"""Extend batch_selections.kind to support meeting attendee disambiguation cards."""
from alembic import op

revision = "0034_meeting_attendee_selection"
down_revision = "0033_contact_read_reply"
branch_labels = None
depends_on = None

OLD_KINDS = "'calendar_create','calendar_update','calendar_delete'"
NEW_KINDS = f"{OLD_KINDS},'meeting_attendees'"


def upgrade():
    op.execute(f"""
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({NEW_KINDS}))
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM public.batch_selections WHERE kind='meeting_attendees';
        ALTER TABLE public.batch_selections
        DROP CONSTRAINT batch_selections_kind_check,
        ADD CONSTRAINT batch_selections_kind_check CHECK (kind IN ({OLD_KINDS}))
    """)
