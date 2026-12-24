"""Independent eureka-dev console. No robot rollout or change to its migration head."""
import argparse
from alembic.config import Config
from alembic.script import ScriptDirectory
from scripts import ops_dev as dev

BASE = "0066_message_activity"
CONSOLE_IMAGE = "crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:5cfc94ccae83fff973b85b788629011047e7c899c488e629b4307ba8f0c5ab6b"
IMAGE = "crpi-vys6y3heliree4l3.cn-beijing.personal.cr.aliyuncs.com/guanyuex-eureka/eureka-v2@sha256:c5d57a5f7b3164254b76ceda1ec125ec25d4b8deae6c7de1e0e5ce2178ae4695"


def projection():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    def migration(name):
        return script.get_revision(name).module
    initial = migration("0064_ops_traces")
    outcomes = migration("0068_ops_outcomes").DDL
    # Apply the same outcome refinement as 0069 using its frozen predecessor.
    from alembic.operations import Operations
    from alembic.migration import MigrationContext
    from io import StringIO
    output = StringIO()
    ctx = MigrationContext.configure(dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": output, "script": script})
    with Operations.context(ctx):
        migration("0069_merge_ops_heads").upgrade()
    return "\n".join([
        initial.DDL,
        migration("0065_ops_reviews").DDL,
        migration("0066_ops_turns").DDL,
        migration("0067_ops_failure_facts").DDL,
        outcomes, output.getvalue(), migration("0070_ops_benchmark").DDL,
        migration("0072_ops_usage_actors").DDL + ";",
        f"COMMENT ON TABLE eureka_ops.spans IS '{initial.PREINSTALLED}';"
    ])


def prepare(commit=False):
    if dev.sql("SELECT version_num FROM alembic_version;") != BASE:
        raise SystemExit("Unexpected database version")
    result = dev.sql("""BEGIN;
        SET LOCAL lock_timeout='500ms';
        SET LOCAL statement_timeout='4s';
        SET LOCAL ROLE eureka_v2_dev_owner;
        DO $$ BEGIN
          IF current_database() <> 'eureka_v2_dev' OR
             (SELECT version_num FROM public.alembic_version) IS DISTINCT FROM '0066_message_activity'
             OR to_regclass('eureka_ops.spans') IS NOT NULL THEN
            RAISE EXCEPTION 'Unexpected target';
          END IF;
        END $$;
    """ + projection() + """
        SELECT count(*) FROM eureka_ops.outcomes;
        SELECT count(*) FROM eureka_ops.bench_cases;
    """ + ("COMMIT;" if commit else "ROLLBACK;"))
    print("Committed" if commit else "Rolled back", "aggregate counts", result.splitlines())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check","schema","roles","identity","console"])
    action = parser.parse_args().action
    if dev.kube(dev.REAL, "config", "current-context") != dev.CONTEXT:
        raise SystemExit("Unexpected cluster")
    if action in ("check","schema"):
        prepare(action == "schema")
    elif action == "roles":
        if dev.sql("SELECT to_regclass('eureka_ops.bench_scores');") != "eureka_ops.bench_scores":
            raise SystemExit("Missing console tables")
        dev.roles(BASE, benchmark=True)
    else:
        dev.service(IMAGE if action == "identity" else CONSOLE_IMAGE, action == "identity")
