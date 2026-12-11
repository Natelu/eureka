"""Support bounded status lookups in an employee's private conversation."""
from alembic import op

revision = "0053_private_write_status"
down_revision = "0052_group_reply_kind"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE INDEX event_inbox_private_write_recent_idx ON public.event_inbox
            (tenant_id, installation_id, actor_ref, conversation_ref, received_at DESC, event_key DESC)
        WHERE conversation_kind='private' AND command IN ('calendar_write','calendar_batch','todo_write')
    """)


def downgrade():
    op.drop_index("event_inbox_private_write_recent_idx", table_name="event_inbox", schema="public")
