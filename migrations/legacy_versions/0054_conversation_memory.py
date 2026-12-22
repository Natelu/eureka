"""Short-lived private turns and typed calendar references protected by a clear barrier."""
from alembic import op

revision = "0054_conversation_memory"
down_revision = "0053_private_write_status"
branch_labels = None
depends_on = None

_TABLES = ("conversation_turns", "calendar_context", "message_context", "document_context", "meeting_clarifications")
_COMMANDS = (
    "'help','authorize','self_profile','model_query','calendar_write','todo_write','document_search',"
    "'revoke','authorize_todo_mcp','calendar_batch','cancel_model_query','pause_model_query','resume_model_query'"
)
_REPLIES = (
    "'help_v1','authorize_v1','profile_ok_v1','profile_denied_v1','profile_unavailable_v1',"
    "'calendar_verified_v1','calendar_confirmation_v1','calendar_failed_v1','calendar_unknown_v1',"
    "'todo_verified_v1','todo_failed_v1','todo_unknown_v1','todo_confirmation_v1',"
    "'document_reply_v1','revoked_v1','calendar_read_v1','todo_read_v1','authorize_todo_mcp_v1',"
    "'batch_selection_v1','batch_result_v1','contact_read_v1','group_read_v1','message_todo_notice_v1',"
    "'model_query_cancelled_v1','model_query_not_cancelled_v1','model_query_paused_v1',"
    "'model_query_not_paused_v1','model_query_resumed_v1','model_query_not_resumed_v1','todo_read_mcp_v1'"
)


def _constraints(commands, replies):
    op.execute(f"""
        ALTER TABLE public.event_inbox DROP CONSTRAINT event_inbox_command_check,
            ADD CONSTRAINT event_inbox_command_check CHECK (command IN ({commands}));
        ALTER TABLE public.reply_outbox DROP CONSTRAINT reply_outbox_template_check,
            ADD CONSTRAINT reply_outbox_template_check CHECK (template IN ({replies}));
    """)


def upgrade():
    _constraints(_COMMANDS + ",'clear_memory'", _REPLIES + ",'memory_cleared_v1'")
    op.execute("""
        ALTER TABLE public.event_inbox ADD CONSTRAINT clear_memory_private
            CHECK (command <> 'clear_memory' OR conversation_kind='private');
        ALTER TABLE public.reply_outbox ADD CONSTRAINT memory_reply_private
            CHECK (template <> 'memory_cleared_v1' OR conversation_kind='private');
        ALTER TABLE eureka_secrets.calendar_context ADD COLUMN list_kind text
            CHECK (list_kind IN ('calendar','video'));
        CREATE INDEX private_memory_recent_idx ON public.event_inbox
            (tenant_id,installation_id,actor_ref,conversation_ref,received_at DESC)
            WHERE conversation_kind='private';
        CREATE TABLE eureka_secrets.conversation_turns (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            credential_ref uuid NOT NULL REFERENCES eureka_secrets.delegated_tokens(credential_ref) ON DELETE CASCADE,
            ciphertext bytea NOT NULL,
            card_accepted_at timestamptz,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (tenant_id,installation_id,task_id),
            FOREIGN KEY (tenant_id,installation_id,task_id)
                REFERENCES public.tasks(tenant_id,installation_id,task_id) ON DELETE CASCADE
        );
        CREATE INDEX conversation_expiry_idx ON eureka_secrets.conversation_turns
            (tenant_id,installation_id,expires_at);

        CREATE FUNCTION eureka_secrets.lock_private_memory(text,text,text,text) RETURNS void
        LANGUAGE sql AS $$
            SELECT pg_advisory_xact_lock(hashtextextended(jsonb_build_array($1,$2,$3,$4)::text,0))
        $$;

        -- Serialize each context insert with /clear, including late card and outbox workers.
        CREATE FUNCTION eureka_secrets.guard_memory_insert() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE src record;
        BEGIN
            SELECT e.actor_ref,e.conversation_ref,e.received_at INTO STRICT src
              FROM public.tasks t JOIN public.event_inbox e USING (tenant_id,installation_id,event_key)
              WHERE (t.tenant_id,t.installation_id,t.task_id)=(NEW.tenant_id,NEW.installation_id,NEW.task_id)
                AND e.conversation_kind='private';
            PERFORM eureka_secrets.lock_private_memory(
                NEW.tenant_id,NEW.installation_id,src.actor_ref,src.conversation_ref);
            IF EXISTS (
                SELECT 1 FROM public.event_inbox e
                WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=
                      (NEW.tenant_id,NEW.installation_id,src.actor_ref,src.conversation_ref)
                  AND e.conversation_kind='private' AND e.command='clear_memory'
                  AND e.received_at>=src.received_at
            ) THEN RETURN NULL; END IF;
            RETURN NEW;
        END $$;
    """)
    for table in _TABLES:
        op.execute(f"""CREATE TRIGGER guard_memory BEFORE INSERT ON eureka_secrets.{table}
                       FOR EACH ROW EXECUTE FUNCTION eureka_secrets.guard_memory_insert()""")


def downgrade():
    for table in _TABLES:
        op.execute(f"DROP TRIGGER guard_memory ON eureka_secrets.{table}")
    op.execute("""
        DROP FUNCTION eureka_secrets.guard_memory_insert();
        DROP FUNCTION eureka_secrets.lock_private_memory(text,text,text,text);
        DROP TABLE eureka_secrets.conversation_turns;
        ALTER TABLE eureka_secrets.calendar_context DROP COLUMN list_kind;
        DROP INDEX public.private_memory_recent_idx;
        ALTER TABLE public.event_inbox DROP CONSTRAINT clear_memory_private;
        ALTER TABLE public.reply_outbox DROP CONSTRAINT memory_reply_private;
        DELETE FROM public.reply_outbox WHERE template='memory_cleared_v1';
        UPDATE public.event_inbox SET command=NULL WHERE command='clear_memory';
    """)
    _constraints(_COMMANDS, _REPLIES)
