"""Allow private failure and uncertain calendar outcome replies."""
from alembic import op

revision = "0021_calendar_outcome_reply"
down_revision = "0020_calendar_request"
branch_labels = None
depends_on = None

BASE = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1',"
        "'profile_unavailable_v1','calendar_verified_v1','calendar_confirmation_v1'")
OUTCOMES = "'calendar_failed_v1','calendar_unknown_v1'"


def upgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({BASE},{OUTCOMES})),
        ADD CONSTRAINT calendar_outcome_private
            CHECK (template NOT IN ({OUTCOMES}) OR conversation_kind='private')
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM reply_outbox WHERE template IN ({OUTCOMES});
        ALTER TABLE reply_outbox DROP CONSTRAINT calendar_outcome_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({BASE}))
    """)
