"""Allow composed group+document and document+directory reply categories."""

from alembic import op

revision = "0055_composed_reply_kinds"
down_revision = "0054_merge_agent_loop"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE eureka_secrets.contact_read_replies
        DROP CONSTRAINT contact_read_replies_group_kind_check,
        ADD CONSTRAINT contact_read_replies_group_kind_check
        CHECK (group_kind IN ('directory', 'messages', 'documents', 'group_documents', 'document_directory'))
    """)


def downgrade():
    op.execute("""
        DELETE FROM eureka_secrets.contact_read_replies
        WHERE group_kind IN ('group_documents', 'document_directory')
    """)
    op.execute("""
        ALTER TABLE eureka_secrets.contact_read_replies
        DROP CONSTRAINT contact_read_replies_group_kind_check,
        ADD CONSTRAINT contact_read_replies_group_kind_check
        CHECK (group_kind IN ('directory', 'messages', 'documents'))
    """)
