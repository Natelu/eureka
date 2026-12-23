"""Use a scoped private inbox marker to reset transient context without deleting writes."""
from alembic import op

revision = "0062_clear_private_memory"
down_revision = "0061_goal_continuation"
branch_labels = None
depends_on = None

_COMMANDS = (
    "'help','authorize','self_profile','model_query','calendar_write','todo_write','document_search',"
    "'revoke','authorize_todo_mcp','calendar_batch','cancel_model_query','pause_model_query',"
    "'resume_model_query','group_interaction'"
)
_TEMPLATES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1','contact_read_v1','group_read_v1','message_todo_notice_v1',"
    "'model_query_cancelled_v1','model_query_not_cancelled_v1','model_query_paused_v1',"
    "'model_query_not_paused_v1','model_query_resumed_v1','model_query_not_resumed_v1','todo_read_mcp_v1',"
    "'group_interaction_v1','group_private_notice_v1','group_handoff_v1'"
)


def upgrade():
    op.execute(f"""
        ALTER TABLE public.event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({_COMMANDS},'clear_private_memory')),
        ADD CONSTRAINT clear_private_memory_route CHECK (
            command <> 'clear_private_memory' OR conversation_kind='private'
        );
        CREATE INDEX private_memory_clear_lookup ON public.event_inbox
            (tenant_id,installation_id,actor_ref,conversation_ref,received_at DESC)
            WHERE conversation_kind='private' AND command='clear_private_memory';
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES},'memory_cleared_v1')),
        ADD CONSTRAINT clear_private_memory_reply_route CHECK (
            template <> 'memory_cleared_v1' OR conversation_kind='private'
        );
    """)


def downgrade():
    # Markers carry no content. Preserve the event/task ID and any unrelated history.
    op.execute(f"""
        DELETE FROM public.reply_outbox WHERE template='memory_cleared_v1';
        UPDATE public.event_inbox SET command=NULL WHERE command='clear_private_memory';
        DROP INDEX public.private_memory_clear_lookup;
        ALTER TABLE public.event_inbox DROP CONSTRAINT clear_private_memory_route,
        DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({_COMMANDS}));
        ALTER TABLE public.reply_outbox DROP CONSTRAINT clear_private_memory_reply_route,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({_TEMPLATES}));
    """)
