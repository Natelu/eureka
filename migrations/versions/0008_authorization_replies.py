"""Queue private authorization invitations without persisting a plaintext link."""
from alembic import op

revision = "0008_authorization_replies"
down_revision = "0007_grant_secrets"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CHECK (command IN ('help', 'authorize'));
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CHECK (template IN ('help_v1', 'authorize_v1')),
        ADD CONSTRAINT authorization_reply_private
            CHECK (template <> 'authorize_v1' OR conversation_kind = 'private');
        CREATE TABLE eureka_secrets.oauth_reply_states (
            state_hash bytea PRIMARY KEY REFERENCES public.oauth_states (state_hash) ON DELETE CASCADE,
            sealed_state bytea NOT NULL CHECK (octet_length(sealed_state) >= 29)
        )
    """)


def downgrade():
    # Restoring the old checks fails atomically if authorization tasks still exist.
    op.execute("""
        ALTER TABLE reply_outbox DROP CONSTRAINT authorization_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CHECK (template = 'help_v1');
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CHECK (command = 'help')
    """)
    op.drop_table("oauth_reply_states", schema="eureka_secrets")
