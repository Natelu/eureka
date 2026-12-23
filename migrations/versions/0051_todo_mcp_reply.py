"""Identify private todo replies that require the original Todo MCP grant."""
from alembic import op
from migrations.branch_checks import sibling_values

revision = "0051_todo_mcp_reply"
down_revision = "0050_checkpoint_pause"
branch_labels = None
depends_on = None

_REPLIES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1','contact_read_v1','group_read_v1','message_todo_notice_v1',"
    "'model_query_cancelled_v1','model_query_not_cancelled_v1','model_query_paused_v1',"
    "'model_query_not_paused_v1','model_query_resumed_v1','model_query_not_resumed_v1'"
)


def upgrade():
    extra_template = sibling_values("reply_outbox", "template", ['group_interaction_v1', 'group_private_notice_v1', 'group_handoff_v1'])
    op.execute(f"""
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_REPLIES},'todo_read_mcp_v1'{extra_template})),
        ADD CONSTRAINT todo_mcp_read_reply_private CHECK (template<>'todo_read_mcp_v1' OR conversation_kind='private');
    """)


def downgrade():
    extra_template = sibling_values("reply_outbox", "template", ['group_interaction_v1', 'group_private_notice_v1', 'group_handoff_v1'])
    op.execute(f"""
        DELETE FROM eureka_secrets.todo_read_replies p USING public.reply_outbox o
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(o.tenant_id,o.installation_id,o.task_id)
          AND o.template='todo_read_mcp_v1';
        DELETE FROM public.reply_outbox WHERE template='todo_read_mcp_v1';
        ALTER TABLE public.reply_outbox DROP CONSTRAINT todo_mcp_read_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_REPLIES}{extra_template}));
    """)
