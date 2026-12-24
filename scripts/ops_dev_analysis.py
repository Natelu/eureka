"""Deploy only the eureka-dev issue poller, independent of all inbound traffic."""
from importlib import import_module
from pathlib import Path
import re
import secrets

from scripts import ops_dev as dev

NAME = "eureka-ops-analysis"
SECRET = dev.PREFIX + "analysis"


def prepare(commit=False):
    if dev.kube(dev.REAL, "config", "current-context") != dev.CONTEXT:
        raise SystemExit("Unexpected context")
    if dev.sql("select current_database(),version_num,current_setting('log_statement'),"
               "current_setting('log_min_duration_statement') from alembic_version;") != (
            dev.DB+"|0071_merge_agent_loop_activity|none|-1"):
        raise SystemExit("Unexpected migration or logging")
    if dev.sql("select count(*) from pg_roles where rolname='eureka_ops_analysis';") != "0":
        raise SystemExit("Role already exists")
    if SECRET in dev.kube(dev.REAL,"get","secrets","-o","name"):
        raise SystemExit("Credential already exists")
    password = secrets.token_hex(32)
    ddl = import_module("migrations.versions.0073_ops_issues").DDL
    grants = Path("deploy/ops-analysis-grants.sql").read_text("utf8")
    script = f"""BEGIN;
    SET LOCAL lock_timeout='300ms';
    SET LOCAL statement_timeout='2s';
    SET LOCAL ROLE eureka_v2_dev_owner;
    {ddl}
    RESET ROLE;
    CREATE ROLE eureka_ops_analysis LOGIN CONNECTION LIMIT 2 PASSWORD '{password}';
    {grants}
    DO $$ BEGIN
      IF has_table_privilege('eureka_ops_analysis','eureka_ops.payloads','SELECT')
        OR has_table_privilege('eureka_ops_analysis','public.tasks','UPDATE')
        OR has_table_privilege('eureka_ops_analysis','eureka_ops.issue_actions','SELECT')
        OR has_table_privilege('eureka_ops_analysis','eureka_ops.reviews','UPDATE')
        THEN RAISE EXCEPTION 'Unexpected access'; END IF;
    END $$;
    SET LOCAL ROLE eureka_ops_analysis;
    SELECT count(*) FROM eureka_ops.issue_hits;
    """
    if commit:
        dev.secret(dev.REAL, SECRET, {
            "EUREKA_OPS_ANALYSIS_DSN":f"postgresql://eureka_ops_analysis:{password}@postgres:5432/{dev.DB}"})
    print(dev.sql(script + ("COMMIT;" if commit else "ROLLBACK;")))


def rollout(image):
    from scripts.ops_dev_console import CONSOLE_IMAGE
    if (dev.kube(dev.REAL,"config","current-context") != dev.CONTEXT or
            not re.fullmatch(re.escape(CONSOLE_IMAGE.split("@")[0])+r"@sha256:[0-9a-f]{64}",image)):
        raise SystemExit("Unexpected target")
    fields = dev.env("eureka-v2-installation","DINGTALK_TENANT_ID","DINGTALK_INSTALLATION_ID")
    fields += dev.env(SECRET,"EUREKA_OPS_ANALYSIS_DSN")
    spec = dev.pod(image,{"name":"analysis","command":["/app/.venv/bin/python","-m","eureka.ops.analysis"],
                          "env":fields})
    spec["containers"][0]["resources"]["limits"]["cpu"]="200m"
    labels = {"app":NAME}
    dev.create(dev.REAL,{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":NAME},
        "spec":{"replicas":1,"strategy":{"type":"Recreate"},"selector":{"matchLabels":labels},
                "template":{"metadata":{"labels":labels},"spec":spec}}})
