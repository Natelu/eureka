"""Expose turn type and linked write delivery status without business identifiers."""
from alembic import op

revision = "0066_ops_turns"
down_revision = "0065_ops_reviews"
branch_labels = None
depends_on = None

DDL = """
CREATE OR REPLACE VIEW eureka_ops.turn_info WITH (security_barrier=true) AS
SELECT t.tenant_id,t.installation_id,t.task_id,
 CASE WHEN t.event_key LIKE 'reschedule:%' THEN 'reschedule'
      WHEN t.event_key LIKE 'model-question-choice:%' THEN 'choice'
      WHEN t.event_key LIKE 'model-question-reset:%' THEN 'reset'
      WHEN t.event_key LIKE 'goal-resume:%' THEN 'continuation'
      ELSE 'message' END AS origin
FROM public.tasks t JOIN public.event_inbox i USING (tenant_id,installation_id,event_key)
WHERE i.command IN ('model_query','group_interaction');

CREATE OR REPLACE VIEW eureka_ops.write_deliveries WITH (security_barrier=true) AS
SELECT c.tenant_id,c.installation_id,c.trace_id AS task_id,d.delivery_status,d.created_at,d.accepted_at
FROM public.tasks c
JOIN public.event_inbox i USING (tenant_id,installation_id,event_key)
JOIN public.reply_outbox d USING (tenant_id,installation_id,task_id)
JOIN public.tasks p ON (p.tenant_id,p.installation_id,p.task_id)=(c.tenant_id,c.installation_id,c.trace_id)
JOIN public.event_inbox src ON (src.tenant_id,src.installation_id,src.event_key)=(p.tenant_id,p.installation_id,p.event_key)
WHERE src.command='model_query' AND src.conversation_kind='private'
  AND i.conversation_kind='private' AND d.conversation_kind='private'
  AND (i.actor_ref,i.conversation_ref)=(src.actor_ref,src.conversation_ref)
  AND d.destination_ref=i.actor_ref
  AND ((i.command='calendar_write' AND c.event_key='model-calendar:'||c.trace_id::text)
    OR (i.command='todo_write' AND c.event_key='model-todo:'||c.trace_id::text));
"""


def upgrade():
    op.execute(DDL)


def downgrade():
    op.execute("DROP VIEW eureka_ops.write_deliveries, eureka_ops.turn_info")
