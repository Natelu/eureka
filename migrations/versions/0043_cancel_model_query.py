"""Support acknowledged cancellation of an unclaimed private Agent request."""
from alembic import op
from migrations.branch_checks import sibling_values

revision = "0043_cancel_model_query"
down_revision = "0042_message_todo_notice"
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



def upgrade():
    extra_command = sibling_values("event_inbox", "command", ['group_interaction'])
    extra_template = sibling_values("reply_outbox", "template", ['group_interaction_v1', 'group_private_notice_v1', 'group_handoff_v1'])
    op.execute(f"""
        ALTER TABLE public.event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({_COMMANDS},'cancel_model_query'{extra_command})),
        ADD CONSTRAINT cancel_model_query_private CHECK (
            command <> 'cancel_model_query' OR conversation_kind='private'
        );

        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES},{_CANCEL_TEMPLATES}{extra_template})),
        ADD CONSTRAINT cancel_model_query_reply_private CHECK (
            template NOT IN ({_CANCEL_TEMPLATES}) OR conversation_kind='private'
        );
    """)


def downgrade():
    extra_command = sibling_values("event_inbox", "command", ['group_interaction'])
    extra_template = sibling_values("reply_outbox", "template", ['group_interaction_v1', 'group_private_notice_v1', 'group_handoff_v1'])
    op.execute(f"""
        DELETE FROM public.reply_outbox WHERE template IN ({_CANCEL_TEMPLATES});
        UPDATE public.event_inbox SET command=NULL WHERE command='cancel_model_query';
        ALTER TABLE public.event_inbox DROP CONSTRAINT cancel_model_query_private,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({_COMMANDS}{extra_command}));
        ALTER TABLE public.reply_outbox DROP CONSTRAINT cancel_model_query_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES}{extra_template}));
    """)
