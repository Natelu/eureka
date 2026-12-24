"""Stage Eureka Dev operations without changing callback or business API deployments."""
import json
import secrets
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REAL = "eureka-dev"
ALPHA = "alpha-eureka-dev"
CONTEXT = "kubernetes-admin@kubernetes"
DB = "eureka_v2_dev"
DNS = "ops-identity.alpha-eureka-dev.svc.cluster.local"
REPO = "nmhhht2-registry.cucloud.cn/eureka/eureka"
HEAD = "0069_merge_ops_heads"
PREFIX = "eureka-dev-ops-"


def kube(ns, *args, data=None):
    result = subprocess.run(["kubectl","--context",CONTEXT,"-n",ns,"--request-timeout=25s",*args],
                            input=data, capture_output=True, timeout=35)
    if result.returncode:
        raise SystemExit(f"{ns} {args[0]} failed (output withheld)")
    return result.stdout.decode().strip()


def sql(statement):
    return kube(REAL, "exec","-i","deploy/postgres","--","sh","-ec",
                'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d eureka_v2_dev',
                data=statement.encode())


def create(ns, obj):
    obj["metadata"]["namespace"] = ns
    name = obj["metadata"]["name"]
    kube(ns,"create","-f","-",data=json.dumps(obj).encode())
    print(ns, obj["kind"], name, "created",flush=True)


def secret(ns, name, fields):
    create(ns, {"apiVersion":"v1","kind":"Secret","metadata":{"name":name},"stringData":fields})


def bridge():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    for ns in (REAL, ALPHA):
        if PREFIX+"bridge" in kube(ns,"get","secrets","-o","name"):
            raise SystemExit("Bridge already provisioned")
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,DNS)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=10)).not_valid_after(now+timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(DNS)]),critical=False)
            .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
            .sign(key, hashes.SHA256()))
    shared = {"tls.crt":cert.public_bytes(serialization.Encoding.PEM).decode(),
              "OPS_BRIDGE_TOKEN":secrets.token_urlsafe(48)}
    secret(ALPHA,PREFIX+"bridge",{**shared,"tls.key":key.private_bytes(
        serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()).decode()})
    secret(REAL,PREFIX+"bridge",shared)
    print("Renew before",cert.not_valid_after_utc.date())


def roles(expected=HEAD, benchmark=False):
    if sql("select current_database(),version_num,current_setting('log_statement'),"
           "current_setting('log_min_duration_statement') from alembic_version;") != DB+"|"+expected+"|none|-1":
        raise SystemExit("Check migration or logging")
    if sql("select count(*) from pg_roles where rolname like 'eureka_ops_%';") != "0":
        raise SystemExit("Existing roles")
    if any(PREFIX+s in kube(REAL,"get","secrets","-o","name") for s in ("reader","collector","review")):
        raise SystemExit("Existing credentials")
    passwords = {kind:secrets.token_hex(32) for kind in ("read","write","review")}
    dsn = {k:f"postgresql://eureka_ops_{k}:{v}@postgres:5432/{DB}" for k,v in passwords.items()}
    key = secrets.token_hex(32)
    secret(REAL,PREFIX+"reader",{"EUREKA_OPS_READ_DSN":dsn["read"]})
    secret(REAL,PREFIX+"collector",{"EUREKA_OPS_WRITE_DSN":dsn["write"],"EUREKA_OPS_PAYLOAD_KEY":key,
                                    "EUREKA_OPS_IDENTITY_KEY":secrets.token_hex(32),"EUREKA_OPS_DETAIL_SCOPE":"installation"})
    secret(REAL,PREFIX+"review",{"EUREKA_OPS_REVIEW_DSN":dsn["review"],"EUREKA_OPS_PAYLOAD_KEY":key})
    statements = "".join(f"CREATE ROLE eureka_ops_{role} LOGIN CONNECTION LIMIT 8 PASSWORD '{value}';"
                         for role,value in passwords.items())
    sql("BEGIN; SET LOCAL lock_timeout='1s';"+statements+"""
      GRANT CONNECT ON DATABASE eureka_v2_dev TO eureka_ops_read,eureka_ops_review;
      GRANT USAGE ON SCHEMA eureka_ops TO eureka_ops_read,eureka_ops_review,eureka_ops_write;
      GRANT SELECT ON eureka_ops.events,eureka_ops.collector_health,eureka_ops.eval_runs,
        eureka_ops.spans,eureka_ops.traces,eureka_ops.deliveries,eureka_ops.backlog,
        eureka_ops.writes TO eureka_ops_read;
      GRANT INSERT ON eureka_ops.events,eureka_ops.spans,eureka_ops.payloads TO eureka_ops_write;
      GRANT SELECT,INSERT,UPDATE ON eureka_ops.collector_health TO eureka_ops_write;
      GRANT SELECT ON eureka_ops.payloads,eureka_ops.spans,eureka_ops.traces TO eureka_ops_review;
      GRANT INSERT ON eureka_ops.access_audit TO eureka_ops_review;
      GRANT EXECUTE ON FUNCTION eureka_ops.purge_expired() TO eureka_ops_write;
    """+Path("deploy/ops-review-grants.sql").read_text("utf8")+
        (Path("deploy/ops-benchmark-grants.sql").read_text("utf8") if benchmark else "")+
        ("GRANT SELECT ON eureka_ops.usage_actors TO eureka_ops_review;" if benchmark else "")+"COMMIT;")
    print("Scoped roles ready")


def env(secret_name, *fields):
    return [{"name":key,"valueFrom":{"secretKeyRef":{"name":secret_name,"key":key}}} for key in fields]


def pod(image, c):
    c.update(image=image,securityContext={"allowPrivilegeEscalation":False,"readOnlyRootFilesystem":True,
             "capabilities":{"drop":["ALL"]}},resources={"requests":{"cpu":"25m","memory":"64Mi"},
             "limits":{"cpu":"400m","memory":"256Mi"}})
    return {"automountServiceAccountToken":False,"securityContext":{"runAsNonRoot":True,
            "runAsUser":65532,"fsGroup":65532,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[c]}


def migrate(image):
    spec = pod(image,{"name":"ops-schema","command":["/app/.venv/bin/alembic","upgrade",HEAD],
                      "env":env("eureka-v2-db-owner","DATABASE_URL")+[
                          {"name":"PGOPTIONS","value":"-c lock_timeout=1s -c statement_timeout=20s"}]})
    spec["restartPolicy"]="Never"
    if sql("select version_num from alembic_version;")!="0064_legacy_clear_history":
        raise SystemExit("Unexpected migration base")
    create(REAL,{"apiVersion":"batch/v1","kind":"Job","metadata":{"name":"ops-schema-0069"},
                 "spec":{"backoffLimit":0,"activeDeadlineSeconds":150,"template":{"spec":spec}}})


def service(image, remote):
    ns, name, port, installation = (ALPHA,"ops-identity",8443,"alpha-eureka-installation") if remote else (
        REAL,"eureka-ops-oa",8080,"eureka-v2-installation")
    args = ["/app/.venv/bin/uvicorn","eureka.ops.oa:"+("identity_service" if remote else "create"),
            "--factory","--port",str(port),"--host","0.0.0.0","--no-access-log","--no-proxy-headers"]
    fields = env(installation,"DINGTALK_CLIENT_ID","DINGTALK_CLIENT_SECRET","DINGTALK_TENANT_ID")
    fields += env(PREFIX+"bridge","OPS_BRIDGE_TOKEN")
    files = ["tls.crt"]
    if remote:
        args += ["--ssl-keyfile","/etc/bridge/tls.key","--ssl-certfile","/etc/bridge/tls.crt"]
        files.append("tls.key")
    else:
        fields += env(installation,"DINGTALK_INSTALLATION_ID")+env(PREFIX+"collector","EUREKA_OPS_IDENTITY_KEY")
        fields += env(PREFIX+"reader","EUREKA_OPS_READ_DSN")+env(PREFIX+"review","EUREKA_OPS_REVIEW_DSN","EUREKA_OPS_PAYLOAD_KEY")
    c = {"name":"console","command":args,"env":fields,
         "readinessProbe":{"tcpSocket":{"port":port}} if remote else {"httpGet":{"path":"/ops/admin/","port":port}},
         "volumeMounts":[{"name":n,"mountPath":"/etc/"+n,"readOnly":True} for n in ("ops","bridge")]}
    spec = pod(image,c)
    spec["volumes"] = [{"name":"ops","secret":{"secretName":installation,
                         "items":[{"key":"EUREKA_PRIVATE_MEMBERS","path":"members"}]}},
                       {"name":"bridge","secret":{"secretName":PREFIX+"bridge","defaultMode":288,
                         "items":[{"key":n,"path":n} for n in files]}}]
    labels = {"app":name}
    create(ns,{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":name},
               "spec":{"replicas":1,"selector":{"matchLabels":labels},
                       "template":{"metadata":{"labels":labels},"spec":spec}}})
    create(ns,{"apiVersion":"v1","kind":"Service","metadata":{"name":name},
               "spec":{"selector":labels,"ports":[{"port":port,"targetPort":port}]}})


def capture(image, component, previous):
    name = "eureka-v2-" + component
    dep = json.loads(kube(REAL,"get","deploy",name,"-o","json"))
    containers = dep["spec"]["template"]["spec"]["containers"]
    if len(containers)!=1 or containers[0]["name"]!=component or containers[0]["image"]!=previous:
        raise SystemExit("Unexpected workload")
    if any(e["name"].startswith("EUREKA_OPS_") for e in containers[0]["env"]):
        raise SystemExit("Capture settings already exist")
    if sql("select version_num from alembic_version;") != HEAD:
        raise SystemExit("Verify migration")
    if sql("select count(*) from tasks where status not in ('EXPIRED','CANCELLED','FAILED','UNKNOWN','SUCCEEDED');")!="0":
        raise SystemExit("Wait for idle tasks")
    fields = env(PREFIX+"collector","EUREKA_OPS_IDENTITY_KEY","EUREKA_OPS_WRITE_DSN",
                 "EUREKA_OPS_DETAIL_SCOPE","EUREKA_OPS_PAYLOAD_KEY")
    fields += [{"name":n,"value":"1"} for n in ("EUREKA_OPS_CAPTURE_ENABLED","EUREKA_OPS_DETAIL_ENABLED")]
    fields.append({"name":"EUREKA_BUILD_SHA","value":image.split("@")[1]})
    path = "/spec/template/spec/containers/0"
    patch = [{"op":"test","path":"/metadata/resourceVersion","value":dep["metadata"]["resourceVersion"]},
             {"op":"replace","path":path+"/image","value":image},
             {"op":"replace","path":"/spec/strategy","value":{"type":"RollingUpdate",
               "rollingUpdate":{"maxSurge":1,"maxUnavailable":0}}},
             {"op":"add","path":"/spec/minReadySeconds","value":15}]
    patch += [{"op":"add","path":path+"/env/-","value":field} for field in fields]
    for flags in (["--dry-run=server"],[]):
        kube(REAL,"patch","deployment",name,"--type=json","-p",json.dumps(patch),*flags)
    print("Rolling",name)


if __name__ == "__main__":
    import re
    if kube(REAL,"config","current-context") != CONTEXT:
        raise SystemExit("Unexpected context")
    mode = sys.argv[1]
    if mode == "bridge":
        bridge()
    elif mode == "roles":
        roles()
    else:
        if not all(re.fullmatch(r"sha256:[a-f0-9]{64}",v) for v in sys.argv[2:]):
            raise SystemExit("Expected immutable digest")
        image = REPO+"@"+sys.argv[2]
        if mode == "migrate":
            migrate(image)
        elif mode in ("identity","console"):
            service(image,mode=="identity")
        elif mode in ("worker","bot"):
            capture(image,mode,REPO+"@"+sys.argv[3])
        else:
            raise SystemExit("Unknown stage")
