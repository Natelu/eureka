"""Operational outcome accounting. Preserve the original task and delivery records."""
from alembic import op

revision = "0068_ops_outcomes"
down_revision = "0067_ops_failure_facts"
branch_labels = None
depends_on = None

DDL = """
CREATE TABLE IF NOT EXISTS eureka_ops.help_labels (
    tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
    label text NOT NULL CHECK (label IN ('greeting','capability')),
    PRIMARY KEY (tenant_id,installation_id,task_id)
);

CREATE OR REPLACE VIEW eureka_ops.help_candidates WITH (security_barrier=true) AS
SELECT t.tenant_id,t.installation_id,t.task_id
FROM eureka_ops.traces t JOIN public.reply_outbox d USING (tenant_id,installation_id,task_id)
LEFT JOIN public.self_profile_checks p USING (tenant_id,installation_id,task_id)
WHERE d.template='help_v1' AND (t.status='SUCCEEDED' OR (t.status='FAILED' AND p.result_code='Unsupported'));

CREATE OR REPLACE VIEW eureka_ops.outcomes WITH (security_barrier=true) AS
WITH markers AS (
    SELECT DISTINCT ON (tenant_id,installation_id,task_id)
      tenant_id,installation_id,task_id,name AS stage,outcome AS code
    FROM eureka_ops.events WHERE kind='diagnostic'
    ORDER BY tenant_id,installation_id,task_id,created_at DESC,event_id DESC
), evidence AS (
    SELECT DISTINCT ON (tenant_id,installation_id,task_id)
      tenant_id,installation_id,task_id,kind,name,outcome,details->>'step_id' AS step
    FROM eureka_ops.events WHERE kind IN ('model','tool','decision')
      AND outcome IN ('failed','failure','error','timeout','invalid_proposal','denied','unavailable',
          'unsupported','transport_error','provider_error','rate_limited','access_denied','invalid_argument',
          'response_deadline_exceeded','response_too_large','invalid_response')
    ORDER BY tenant_id,installation_id,task_id,created_at DESC,event_id DESC
), receipts AS (
    SELECT DISTINCT ON (tenant_id,installation_id,task_id)
      tenant_id,installation_id,task_id,template='help_v1' AS is_help,delivery_status
    FROM public.reply_outbox ORDER BY tenant_id,installation_id,task_id,created_at DESC,template
), facts AS (
    SELECT t.tenant_id,t.installation_id,t.task_id,t.status AS raw_status,t.created_at,
      d.is_help,d.delivery_status,m.stage,m.code,e.kind,e.name,e.step,e.outcome,
      CASE WHEN d.is_help AND (t.status='SUCCEEDED' OR p.result_code='Unsupported')
           THEN coalesce(m.code,h.label) END AS opening,
      CASE WHEN p.result_code IN ('Unsupported','PermissionDenied','CredentialRevoked','InvalidArgument','Transient')
           THEN p.result_code END AS check_code
    FROM eureka_ops.traces t
    LEFT JOIN public.self_profile_checks p USING (tenant_id,installation_id,task_id)
    LEFT JOIN markers m USING (tenant_id,installation_id,task_id)
    LEFT JOIN evidence e USING (tenant_id,installation_id,task_id)
    LEFT JOIN receipts d USING (tenant_id,installation_id,task_id)
    LEFT JOIN eureka_ops.help_labels h USING (tenant_id,installation_id,task_id)
), classified AS (
    SELECT *,CASE WHEN opening IN ('greeting','capability') THEN opening
      WHEN raw_status NOT IN ('FAILED','UNKNOWN') THEN 'other'
      WHEN code IN ('credential_revoked','permission_denied','group_not_found','context_reset',
                    'selection_open','selection_expired','source_unverified','context_missing','turn_limit',
                    'resume_expired','reschedule_expired','already_handled',
                    'past_meeting','invalid_input','no_proposal') THEN 'business'
      WHEN code IS NOT NULL THEN 'system'
      WHEN check_code IN ('CredentialRevoked','PermissionDenied','InvalidArgument') THEN 'business'
      WHEN check_code='Transient' OR outcome IN ('failed','error','timeout','unavailable','transport_error',
        'provider_error','rate_limited','access_denied','response_deadline_exceeded','response_too_large',
        'invalid_response','invalid_proposal') THEN 'system'
      WHEN outcome IN ('denied','invalid_argument','unsupported') THEN 'business'
      ELSE 'unknown' END AS classification
    FROM facts
)
SELECT tenant_id,installation_id,task_id,created_at,raw_status,classification,
  CASE WHEN classification IN ('greeting','capability') THEN 'SUCCEEDED' ELSE raw_status END AS status,
  is_help,delivery_status,
  CASE WHEN classification IN ('greeting','capability') THEN classification
       ELSE coalesce(code,check_code,outcome,'Unclassified') END AS reason,
  coalesce(stage,CASE WHEN check_code IN ('CredentialRevoked','PermissionDenied') THEN 'authorization'
         WHEN check_code='InvalidArgument' THEN 'validation' WHEN check_code='Unsupported' THEN 'routing'
         ELSE kind END,'terminal') AS stage,
  name AS observed_name,step AS observed_step,outcome AS observed_outcome
FROM classified;
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP VIEW eureka_ops.outcomes, eureka_ops.help_candidates; DROP TABLE eureka_ops.help_labels")
