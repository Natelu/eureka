"""Expose only allowlisted failure codes and the latest reply status."""
from alembic import op

revision = "0067_ops_failure_facts"
down_revision = "0066_ops_turns"
branch_labels = None
depends_on = None

DDL = """
CREATE OR REPLACE VIEW eureka_ops.failure_facts WITH (security_barrier=true) AS
SELECT t.tenant_id,t.installation_id,t.task_id,
 CASE WHEN p.result_code IN ('Unsupported','PermissionDenied','CredentialRevoked',
    'InvalidArgument','Transient') THEN p.result_code ELSE 'Unclassified' END AS reason,
 d.is_help,d.delivery_status
FROM eureka_ops.traces t
LEFT JOIN public.self_profile_checks p USING (tenant_id,installation_id,task_id)
LEFT JOIN LATERAL (
 SELECT template='help_v1' AS is_help,delivery_status
 FROM public.reply_outbox o
 WHERE (o.tenant_id,o.installation_id,o.task_id)=(t.tenant_id,t.installation_id,t.task_id)
 ORDER BY o.created_at DESC,o.template LIMIT 1
) d ON true
WHERE t.status='FAILED';
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP VIEW eureka_ops.failure_facts")
