"""Read-only business projection and isolated, expiring trace content."""
from alembic import op

revision = "0064_ops_traces"
down_revision = "0063_ops_admin"
branch_labels = None
depends_on = None


DDL = """
        CREATE VIEW eureka_ops.traces WITH (security_barrier=true) AS
        SELECT e.tenant_id,e.installation_id,t.task_id,e.received_at AS created_at,
               e.conversation_kind,t.status,t.trace_id AS runtime_trace_id,
               t.accepted_read_card IS NOT NULL AS card_accepted
        FROM public.event_inbox e JOIN public.tasks t USING (tenant_id,installation_id,event_key)
        WHERE e.command IN ('model_query','group_interaction');

        CREATE VIEW eureka_ops.deliveries WITH (security_barrier=true) AS
        SELECT tenant_id,installation_id,task_id,delivery_status,created_at,accepted_at
        FROM public.reply_outbox;

        CREATE VIEW eureka_ops.backlog AS
        SELECT tenant_id,installation_id,count(*) AS jobs,
            count(*) FILTER (WHERE lease_until>now()) AS leased
        FROM public.jobs GROUP BY tenant_id,installation_id;

        CREATE VIEW eureka_ops.writes AS
        SELECT tenant_id,installation_id,task_id,status,verified_at FROM public.write_operations;

        CREATE TABLE eureka_ops.spans (
            tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
            span_id uuid NOT NULL, kind text NOT NULL, name text NOT NULL, outcome text NOT NULL,
            step_no integer, duration_ms integer, build text NOT NULL, created_at timestamptz NOT NULL,
            limited boolean NOT NULL, session_key text NOT NULL,
            PRIMARY KEY (tenant_id,installation_id,task_id,span_id)
        );
        CREATE INDEX spans_recent ON eureka_ops.spans(tenant_id,installation_id,task_id,created_at);
        CREATE INDEX events_task ON eureka_ops.events(tenant_id,installation_id,task_id,created_at);
        CREATE TABLE eureka_ops.payloads (
            tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
            span_id uuid NOT NULL, ciphertext bytea NOT NULL,
            expires_at timestamptz NOT NULL DEFAULT now()+interval '30 days',
            PRIMARY KEY (tenant_id,installation_id,task_id,span_id),
            FOREIGN KEY (tenant_id,installation_id,task_id,span_id)
              REFERENCES eureka_ops.spans ON DELETE CASCADE
        );
        CREATE INDEX payloads_expiry ON eureka_ops.payloads(expires_at);
        CREATE TABLE eureka_ops.access_audit (
            tenant_id text NOT NULL, installation_id text NOT NULL, task_id uuid NOT NULL,
            operator_name text NOT NULL, accessed_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX spans_age ON eureka_ops.spans(created_at);
        CREATE INDEX events_age ON eureka_ops.events(created_at);
        CREATE FUNCTION eureka_ops.purge_expired() RETURNS void
          LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $body$
          DELETE FROM eureka_ops.payloads WHERE ctid IN (
            SELECT ctid FROM eureka_ops.payloads WHERE expires_at<=now() LIMIT 500 FOR UPDATE SKIP LOCKED);
          DELETE FROM eureka_ops.spans WHERE ctid IN (
            SELECT ctid FROM eureka_ops.spans WHERE created_at<now()-interval '90 days' LIMIT 500 FOR UPDATE SKIP LOCKED);
          DELETE FROM eureka_ops.events WHERE ctid IN (
            SELECT ctid FROM eureka_ops.events WHERE created_at<now()-interval '90 days' LIMIT 500 FOR UPDATE SKIP LOCKED);
        $body$;
        REVOKE ALL ON FUNCTION eureka_ops.purge_expired() FROM PUBLIC;
    """
PREINSTALLED = "eureka-ops-bootstrap:0064_ops_traces:v1"


def upgrade():
    # A standalone console can precede the robot release. Only adopt our
    # transactionally installed projection, never an arbitrary existing table.
    if not op.get_context().as_sql and op.get_bind().exec_driver_sql(
        "SELECT obj_description(to_regclass('eureka_ops.spans'), 'pg_class')"
    ).scalar() == PREINSTALLED:
        return
    op.execute(DDL)


def downgrade():
    op.execute("""
        DROP FUNCTION eureka_ops.purge_expired();
        DROP INDEX eureka_ops.events_age;
        DROP VIEW eureka_ops.traces,eureka_ops.deliveries,eureka_ops.backlog,eureka_ops.writes;
        DROP TABLE eureka_ops.payloads,eureka_ops.spans,eureka_ops.access_audit;
        DROP INDEX eureka_ops.events_task;
    """)
