"""Allow the group search template while retaining the private reply storage."""
from alembic import op

revision = "0035_group_read_reply"
down_revision = "0034_meeting_attendee_selection"
branch_labels = None
depends_on = None

TEMPLATES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1','contact_read_v1'"
)


def upgrade():
    op.execute(f"""
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},'group_read_v1')),
        ADD CONSTRAINT group_read_reply_private CHECK (template <> 'group_read_v1' OR conversation_kind='private');
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM eureka_secrets.contact_read_replies p USING public.reply_outbox o
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(o.tenant_id,o.installation_id,o.task_id)
          AND o.template='group_read_v1';
        DELETE FROM public.reply_outbox WHERE template='group_read_v1';
        ALTER TABLE public.reply_outbox DROP CONSTRAINT group_read_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}));
    """)
