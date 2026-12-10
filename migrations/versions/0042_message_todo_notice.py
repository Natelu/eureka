"""Allow private clarification notices for group messages converted to todos."""
from alembic import op

revision = "0042_message_todo_notice"
down_revision = "0041_read_card_dispatch"
branch_labels = None
depends_on = None

_TEMPLATES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1','contact_read_v1','group_read_v1'"
)


def upgrade():
    op.execute(f"""
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES},'message_todo_notice_v1')),
        ADD CONSTRAINT message_todo_notice_private CHECK (
            template <> 'message_todo_notice_v1' OR conversation_kind = 'private'
        );
    """)


def downgrade():
    op.execute(f"""
        DELETE FROM eureka_secrets.calendar_read_replies p USING public.reply_outbox o
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(o.tenant_id,o.installation_id,o.task_id)
          AND o.template='message_todo_notice_v1';
        DELETE FROM public.reply_outbox WHERE template='message_todo_notice_v1';
        ALTER TABLE public.reply_outbox DROP CONSTRAINT message_todo_notice_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES}));
    """)
