"""Add CANCELLED write status and encrypted confirmation card callback storage."""
from alembic import op

revision = "0030_confirmation_cards"
down_revision = "0029_todo_mcp_oauth"
branch_labels = None
depends_on = None

PREVIOUS = "'WAITING','CONFIRMED','DISPATCHED','UNKNOWN','VERIFYING','VERIFIED','EXPIRED'"


def upgrade():
    op.execute(f"""
        ALTER TABLE write_operations DROP CONSTRAINT write_operations_status_check,
        ADD CONSTRAINT write_operations_status_check CHECK (status IN ({PREVIOUS},'CANCELLED'));

        CREATE TABLE eureka_secrets.confirmation_cards (
            operation_id uuid PRIMARY KEY
                REFERENCES public.write_operations (operation_id) ON DELETE CASCADE,
            callback_token_hash bytea NOT NULL UNIQUE
                CHECK (octet_length(callback_token_hash) = 32),
            sealed_context bytea NOT NULL
                CHECK (octet_length(sealed_context) >= 29),
            expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '10 minutes'
        )
    """)


def downgrade():
    op.execute(f"""
        DROP TABLE eureka_secrets.confirmation_cards;
        UPDATE write_operations SET status='EXPIRED' WHERE status='CANCELLED';
        ALTER TABLE write_operations DROP CONSTRAINT write_operations_status_check,
        ADD CONSTRAINT write_operations_status_check CHECK (status IN ({PREVIOUS}))
    """)
