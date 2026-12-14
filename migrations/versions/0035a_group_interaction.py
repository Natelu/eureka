"""Persist only short-lived, encrypted group interaction payloads."""
from alembic import op
from migrations.branch_checks import sibling_values

revision = "0035a_group_interaction"
down_revision = "0035_group_read_reply"
branch_labels = None
depends_on = None

COMMANDS = ("'help','authorize','self_profile','model_query','calendar_write','todo_write',"
            "'document_search','revoke','authorize_todo_mcp','calendar_batch'")
TEMPLATES = ("'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
             "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
             "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
             "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
             "'batch_selection_v1','batch_result_v1','contact_read_v1','group_read_v1'")
GROUP_TEMPLATES = "'group_interaction_v1','group_private_notice_v1','group_handoff_v1'"
NONTERMINAL = "'calendar_confirmation_v1','todo_confirmation_v1','batch_selection_v1'"


def upgrade():
    extra_command = sibling_values("event_inbox", "command", ['cancel_model_query', 'pause_model_query', 'resume_model_query'])
    extra_template = sibling_values("reply_outbox", "template", ['message_todo_notice_v1', 'todo_read_mcp_v1', 'model_query_cancelled_v1', 'model_query_not_cancelled_v1', 'model_query_paused_v1', 'model_query_not_paused_v1', 'model_query_resumed_v1', 'model_query_not_resumed_v1'])
    op.execute(f"""
        ALTER TABLE public.event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS},'group_interaction'{extra_command}));
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES},{GROUP_TEMPLATES}{extra_template})),
        ADD CONSTRAINT group_interaction_reply_route CHECK (
            (template <> 'group_private_notice_v1' OR conversation_kind='group')
            AND (template <> 'group_handoff_v1' OR conversation_kind='private')
        );
        DROP INDEX public.reply_outbox_terminal_unique;
        CREATE UNIQUE INDEX reply_outbox_terminal_unique
            ON public.reply_outbox (tenant_id,installation_id,task_id)
            WHERE template NOT IN ({NONTERMINAL},'group_handoff_v1');
        CREATE TABLE eureka_secrets.group_interaction_payloads (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            part text NOT NULL CHECK (part IN ('request','reply','handoff')),
            ciphertext bytea NOT NULL CHECK (octet_length(ciphertext) >= 29),
            credential_ref uuid,
            expires_at timestamptz NOT NULL DEFAULT (clock_timestamp()+interval '10 minutes'),
            dispatched_at timestamptz,
            PRIMARY KEY (tenant_id,installation_id,task_id,part),
            FOREIGN KEY (tenant_id,installation_id,task_id)
                REFERENCES public.tasks (tenant_id,installation_id,task_id) ON DELETE CASCADE
        );
        CREATE INDEX group_interaction_payload_expiry
            ON eureka_secrets.group_interaction_payloads (tenant_id,installation_id,expires_at);
    """)


def downgrade():
    extra_command = sibling_values("event_inbox", "command", ['cancel_model_query', 'pause_model_query', 'resume_model_query'])
    extra_template = sibling_values("reply_outbox", "template", ['message_todo_notice_v1', 'todo_read_mcp_v1', 'model_query_cancelled_v1', 'model_query_not_cancelled_v1', 'model_query_paused_v1', 'model_query_not_paused_v1', 'model_query_resumed_v1', 'model_query_not_resumed_v1'])
    op.execute(f"""
        DROP TABLE eureka_secrets.group_interaction_payloads;
        DELETE FROM public.reply_outbox WHERE template IN ({GROUP_TEMPLATES});
        DROP INDEX public.reply_outbox_terminal_unique;
        CREATE UNIQUE INDEX reply_outbox_terminal_unique
            ON public.reply_outbox (tenant_id,installation_id,task_id)
            WHERE template NOT IN ({NONTERMINAL});
        DELETE FROM public.jobs j USING public.tasks t, public.event_inbox e
        WHERE (j.tenant_id,j.installation_id,j.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND e.command='group_interaction';
        UPDATE public.tasks t SET status='FAILED' FROM public.event_inbox e
        WHERE (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND e.command='group_interaction' AND t.status IN ('QUEUED','RUNNING');
        UPDATE public.event_inbox SET command=NULL WHERE command='group_interaction';
        ALTER TABLE public.event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({COMMANDS}{extra_command}));
        ALTER TABLE public.reply_outbox DROP CONSTRAINT group_interaction_reply_route,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({TEMPLATES}{extra_template}));
    """)
