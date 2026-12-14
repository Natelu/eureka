"""Join the two independently released histories after compatible constraint upgrades."""

from alembic import op

revision = "0054_merge_agent_loop"
down_revision = ("0039_doc_read_batch_selection", "0053_private_write_status")
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.contact_read_replies
        DROP CONSTRAINT contact_read_replies_group_kind_check,
        ADD CONSTRAINT contact_read_replies_group_kind_check
        CHECK (group_kind IN ('directory', 'messages', 'documents'))
    """)


def downgrade():
    # Never relabel or discard encrypted document replies to force a downgrade.
    op.execute("""
        ALTER TABLE eureka_secrets.contact_read_replies
        DROP CONSTRAINT contact_read_replies_group_kind_check,
        ADD CONSTRAINT contact_read_replies_group_kind_check
        CHECK (group_kind IN ('directory', 'messages'))
    """)
