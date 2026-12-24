"""Read-only projection for mapping captured usage to the actual sender."""
from alembic import op

revision = "0072_ops_usage_actors"
down_revision = "0071_merge_agent_loop_activity"
branch_labels = None
depends_on = None

DDL = """
CREATE OR REPLACE VIEW eureka_ops.usage_actors WITH (security_barrier=true) AS
SELECT DISTINCT e.tenant_id,e.installation_id,e.user_key,i.actor_ref
FROM eureka_ops.events e
JOIN public.tasks t USING (tenant_id,installation_id,task_id)
JOIN public.event_inbox i USING (tenant_id,installation_id,event_key)
WHERE e.user_key IS NOT NULL AND i.actor_ref IS NOT NULL AND i.actor_ref <> ''
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP VIEW eureka_ops.usage_actors")
