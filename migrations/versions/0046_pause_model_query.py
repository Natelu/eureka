"""Add private pause and resume controls for unclaimed Agent requests."""
from alembic import op
from migrations.branch_checks import sibling_values

revision = "0046_pause_model_query"
down_revision = "0045_task_trace"
branch_labels = None
depends_on = None

_COMMANDS = ("'help','authorize','self_profile','model_query','calendar_write',"
             "'todo_write','document_search','revoke','authorize_todo_mcp','calendar_batch'")
_CANCEL_TEMPLATES = "'model_query_cancelled_v1','model_query_not_cancelled_v1'"
_TEMPLATES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1','contact_read_v1','group_read_v1','message_todo_notice_v1'"
)

_ACTIONS = "'pause_model_query','resume_model_query'"
_REPLIES = "'model_query_paused_v1','model_query_not_paused_v1','model_query_resumed_v1','model_query_not_resumed_v1'"


def upgrade():
    extra_command = sibling_values("event_inbox", "command", ['group_interaction'])
    extra_template = sibling_values("reply_outbox", "template", ['group_interaction_v1', 'group_private_notice_v1', 'group_handoff_v1'])
    op.execute(f"""
        ALTER TABLE public.event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({_COMMANDS},'cancel_model_query',{_ACTIONS}{extra_command})),
        ADD CONSTRAINT pause_model_query_private CHECK (command NOT IN ({_ACTIONS}) OR conversation_kind='private');
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES},{_CANCEL_TEMPLATES},{_REPLIES}{extra_template})),
        ADD CONSTRAINT pause_model_query_reply_private CHECK (template NOT IN ({_REPLIES}) OR conversation_kind='private');
    """)


def downgrade():
    extra_command = sibling_values("event_inbox", "command", ['group_interaction'])
    extra_template = sibling_values("reply_outbox", "template", ['group_interaction_v1', 'group_private_notice_v1', 'group_handoff_v1'])
    op.execute(f"""
        DELETE FROM public.jobs j USING public.tasks t
        WHERE (j.tenant_id,j.installation_id,j.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND t.status='PAUSED';
        DELETE FROM eureka_secrets.model_questions q USING public.tasks t
        WHERE (q.tenant_id,q.installation_id,q.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND t.status='PAUSED';
        UPDATE public.tasks SET status='CANCELLED' WHERE status='PAUSED';
        DELETE FROM public.reply_outbox WHERE template IN ({_REPLIES});
        UPDATE public.event_inbox SET command=NULL WHERE command IN ({_ACTIONS});
        ALTER TABLE public.event_inbox DROP CONSTRAINT pause_model_query_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({_COMMANDS},'cancel_model_query'{extra_command}));
        ALTER TABLE public.reply_outbox DROP CONSTRAINT pause_model_query_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES},{_CANCEL_TEMPLATES}{extra_template}));
    """)
