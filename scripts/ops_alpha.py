"""Provision scoped alpha-only ops roles once. No credentials in argv, stdout or files."""
import hashlib
import json
import secrets
import subprocess
import sys

NS = "alpha-eureka-dev"
DB = "eureka_alpha_dev"
PREFIX = "alpha-eureka-ops-"
KUBE = ["kubectl", "--context", "kubernetes-admin@kubernetes", "-n", NS, "--request-timeout=15s"]


def run(args, data=None):
    result = subprocess.run([*KUBE, *args], input=data, text=True, capture_output=True, timeout=25)
    if result.returncode:
        raise SystemExit("Alpha command failed (details suppressed): " + args[0])
    return result.stdout.strip()


def sql(statement):
    return run(["exec","-i","deployment/postgres","--","sh","-ec",
                'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d eureka_alpha_dev'], statement)


def create(name, values):
    run(["create","-f","-"], json.dumps({"apiVersion":"v1","kind":"Secret",
        "metadata":{"namespace":NS,"name":PREFIX+name},"stringData":values}))
    print("Created", PREFIX+name)


def provision():
    if sql("select current_database(),version_num,current_setting('log_statement') from alembic_version;") != (
            DB+"|0062_clear_private_memory|none"):
        raise SystemExit("Unexpected DB revision or statement logging")
    if sql("select count(*) from pg_roles where rolname like 'eureka_ops_%';") != "0":
        raise SystemExit("Existing roles: refusing to replace")
    if PREFIX in run(["get","secrets","-o","name"]):
        raise SystemExit("Existing configuration: refusing to replace")
    passwords = {kind: secrets.token_hex(32) for kind in ("read","write","review")}
    dsn = {k:f"postgresql://eureka_ops_{k}:{v}@postgres:5432/{DB}" for k,v in passwords.items()}
    key = secrets.token_hex(32)
    reviewer = secrets.token_hex(32)
    password = secrets.token_hex(32)
    create("login", {"password":password,"review":"avery:"+reviewer})
    create("reader", {"EUREKA_OPS_ADMIN_PASSWORD":password,"EUREKA_OPS_READ_DSN":dsn["read"]})
    create("collector", {"EUREKA_OPS_WRITE_DSN":dsn["write"],"EUREKA_OPS_PAYLOAD_KEY":key,
                         "EUREKA_OPS_IDENTITY_KEY":secrets.token_hex(32),"EUREKA_OPS_DETAIL_SCOPE":"installation"})
    create("review", {"EUREKA_OPS_REVIEW_DSN":dsn["review"],"EUREKA_OPS_PAYLOAD_KEY":key,
                      "EUREKA_OPS_REVIEWERS":json.dumps({"avery":hashlib.sha256(reviewer.encode()).hexdigest()})})
    sql("BEGIN; SET LOCAL password_encryption='scram-sha-256';" + "".join(
        f"CREATE ROLE eureka_ops_{role} LOGIN CONNECTION LIMIT 8 PASSWORD '{password}';"
        for role,password in passwords.items()) + "COMMIT;")
    print("Created three isolated roles")


def grant():
    if sql("select version_num from alembic_version;") != "0064_ops_traces":
        raise SystemExit("Expected alpha migration 0064")
    sql("""
      BEGIN;
      SET LOCAL lock_timeout='1s';
      GRANT USAGE ON SCHEMA eureka_ops TO eureka_ops_read,eureka_ops_review,eureka_ops_write;
      GRANT SELECT ON eureka_ops.events,eureka_ops.collector_health,eureka_ops.eval_runs,
        eureka_ops.spans,eureka_ops.traces,eureka_ops.deliveries,eureka_ops.backlog,
        eureka_ops.writes TO eureka_ops_read;
      GRANT INSERT ON eureka_ops.events,eureka_ops.spans,eureka_ops.payloads TO eureka_ops_write;
      GRANT SELECT,INSERT,UPDATE ON eureka_ops.collector_health TO eureka_ops_write;
      GRANT SELECT ON eureka_ops.payloads,eureka_ops.spans,eureka_ops.traces TO eureka_ops_review;
      GRANT INSERT ON eureka_ops.access_audit TO eureka_ops_review;
      GRANT EXECUTE ON FUNCTION eureka_ops.purge_expired() TO eureka_ops_write;
      COMMIT;
    """)
    print("Ops grants applied")


if __name__ == "__main__":
    if sys.argv[1:] == ["provision"]:
        provision()
    elif sys.argv[1:] == ["grant"]:
        grant()
    else:
        raise SystemExit("Expected provision or grant")
