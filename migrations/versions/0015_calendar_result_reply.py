"""Admit the fixed, private verified-calendar reply template."""
from alembic import op

revision = "0015_calendar_result_reply"
down_revision = "0014_write_readback"
branch_labels = None
depends_on = None

BASE_TEMPLATES = "'help_v1', 'authorize_v1', 'profile_ok_v1', 'profile_denied_v1', 'profile_unavailable_v1'"


def upgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check
            CHECK (template IN ({BASE_TEMPLATES}, 'calendar_verified_v1')),
        ADD CONSTRAINT calendar_reply_private
            CHECK (template <> 'calendar_verified_v1' OR conversation_kind='private')
    """)


def downgrade():
    op.execute(f"""
        ALTER TABLE reply_outbox DROP CONSTRAINT calendar_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({BASE_TEMPLATES}))
    """)
