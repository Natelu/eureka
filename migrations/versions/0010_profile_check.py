"""Admit the opt-in private self-profile command and its fixed reply templates."""
from alembic import op

revision = "0010_profile_check"
down_revision = "0009_job_leases"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CHECK (command IN ('help', 'authorize', 'self_profile'));
        ALTER TABLE reply_outbox DROP CONSTRAINT reply_outbox_template_check,
        ADD CHECK (template IN ('help_v1', 'authorize_v1', 'profile_ok_v1',
                                'profile_denied_v1', 'profile_unavailable_v1')),
        ADD CONSTRAINT profile_reply_private
            CHECK (template NOT IN ('profile_ok_v1', 'profile_denied_v1', 'profile_unavailable_v1')
                   OR conversation_kind='private');
        CREATE TABLE self_profile_checks (
            tenant_id text NOT NULL,
            installation_id text NOT NULL,
            task_id uuid NOT NULL,
            result_code text NOT NULL CHECK (result_code IN (
                'OK', 'CredentialRevoked', 'PermissionDenied', 'ResourceNotFound',
                'RateLimited', 'Transient', 'Unsupported', 'InvalidArgument'
            )),
            checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (tenant_id, installation_id, task_id),
            FOREIGN KEY (tenant_id, installation_id, task_id)
                REFERENCES tasks (tenant_id, installation_id, task_id)
        )
    """)


def downgrade():
    op.execute("""
        ALTER TABLE reply_outbox DROP CONSTRAINT profile_reply_private,
        DROP CONSTRAINT reply_outbox_template_check,
        ADD CHECK (template IN ('help_v1', 'authorize_v1'));
        ALTER TABLE event_inbox DROP CONSTRAINT event_inbox_command_check,
        ADD CHECK (command IN ('help', 'authorize'))
    """)
    op.drop_table("self_profile_checks")
