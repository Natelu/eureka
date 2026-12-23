"""Alpha only. Publish an offline report and register the running worker without reconfiguring it."""
import argparse
import base64
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
from uuid import UUID

CONTEXT = "kubernetes-admin@kubernetes"
NS = "alpha-eureka-dev"
ROOT = Path(__file__).resolve().parents[1]


def kube(*args, data=None):
    result = subprocess.run(["kubectl","--context",CONTEXT,"-n",NS,"--request-timeout=20s",*args],
                            input=data,capture_output=True,timeout=30)
    if result.returncode:
        raise RuntimeError("Alpha precondition or command failed: "+args[0])
    return result.stdout.decode().strip()


def snapshot():
    if kube("get","service","postgres","-o","jsonpath={.spec.selector.app}") != "postgres-pvc":
        raise RuntimeError("Unexpected database selector")
    pods = json.loads(kube("get","pods","-l","app.kubernetes.io/component=worker,app.kubernetes.io/instance=alpha-eureka-v2",
                           "-o","json"))["items"]
    if len(pods)!=1:
        raise RuntimeError("Wait for a stable worker")
    pod = pods[0]
    info = pod["status"]["containerStatuses"][0]
    image = info["imageID"].split("@")[-1]
    assert info["ready"] and re.fullmatch("sha256:[a-f0-9]{64}",image)
    stamp = info["state"]["running"]["startedAt"]
    datetime.fromisoformat(stamp)
    # No credentials or message data. Hash modules containing the prompt templates.
    code = """
from pathlib import Path
from eureka.ops.collector import runtime_build
import hashlib,os,json,re
folder=Path('/app/src/eureka')
model=os.getenv('MODEL_NAME','')
files=[folder/'agent'/name for name in ('planner.py','group_summary.py','system_prompt.py')]
prompt=hashlib.sha256(b'\\0'.join(p.read_bytes().replace(b'\\r\\n',b'\\n') for p in files if p.exists()))
print(json.dumps([runtime_build(),model if re.fullmatch('[a-zA-Z0-9._:/-]{1,80}',model) else '',prompt.hexdigest()]))
"""
    build,model,prompt = json.loads(kube("exec",pod["metadata"]["name"],"--","/app/.venv/bin/python","-c",code))
    assert re.fullmatch("src-[0-9a-f]{16}",build) and re.fullmatch("[a-f0-9]{64}",prompt)
    git_ref = None
    if image=="sha256:bb14fe10de5d78d317196e3232d7329995e8f3d159afaf81e158837673bf3b4d" and build=="src-91a9dc485e1915c8":
        git_ref = "2b920ab (incremental)"
    return dict(build=build,image=image,git_ref=git_ref,model=model,prompt=prompt,deployed_at=stamp)


def publish(path, apply):
    report = json.loads(path.read_text("utf8"))
    suite = json.loads((ROOT/"scripts/ops_eval_cases/workplace200.json").read_text("utf8"))
    fingerprint = hashlib.sha256(json.dumps(suite,sort_keys=True).encode()).hexdigest()
    if (report["suite"]!="workplace-200@1" or report["summary"]["suite_sha256"]!=fingerprint
        or len(report["cases"])!=len(suite) or len(suite)!=200):
        raise ValueError("Expected reviewed workplace suite")
    UUID(report["run_id"])
    for side in ("baseline","candidate"):
        if not re.fullmatch("[a-f0-9]{40}",report[side]):
            raise ValueError("Missing revision")
    for item,(node,category) in zip(report["cases"],suite.items()):
        if item["title"]!=category+" · "+node.split("::")[-1]:
            raise ValueError("Unexpected case")
    if kube("config","current-context")!=CONTEXT:
        raise RuntimeError("Check current context")
    release=snapshot()
    ddl=runpy.run_path(str(ROOT/"migrations/versions/0070_ops_benchmark.py"))["DDL"]
    grants=(ROOT/"deploy/ops-benchmark-grants.sql").read_text("utf8")
    blob=base64.b64encode(json.dumps({"release":release,"report":report}).encode()).decode()
    # Alpha pre-stages ops objects only. Do not advance the Alembic business head.
    statement="""BEGIN;
SET LOCAL lock_timeout='750ms';
SET LOCAL statement_timeout='5s';
SET LOCAL ROLE eureka_alpha_owner;
DO $$ BEGIN
 IF current_database()<>'eureka_alpha_dev' OR
   (SELECT count(*) FROM alembic_version WHERE version_num IN ('0064_ops_traces','0070_ops_benchmark'))<>1 OR
   (SELECT count(DISTINCT (tenant_id,installation_id)) FROM eureka_ops.traces)<>1
 THEN RAISE EXCEPTION 'Unexpected Alpha scope'; END IF;
END $$;
"""+ddl+grants+"""
WITH data AS (SELECT convert_from(decode('"""+blob+"""','base64'),'UTF8')::jsonb AS j),
 input AS (SELECT tenant_id,installation_id,j->'release' AS r,j->'report' AS b
 FROM (SELECT DISTINCT tenant_id,installation_id FROM eureka_ops.traces) s CROSS JOIN data),
 registered AS (
 INSERT INTO eureka_ops.releases
 SELECT tenant_id,installation_id,r->>'build',r->>'image',r->>'git_ref',r->>'model',r->>'prompt',
 (r->>'deployed_at')::timestamptz FROM input ON CONFLICT DO NOTHING)
 INSERT INTO eureka_ops.eval_runs(tenant_id,installation_id,run_id,suite,baseline,candidate,created_at,summary,cases)
 SELECT tenant_id,installation_id,(b->>'run_id')::uuid,b->>'suite',b->>'baseline',b->>'candidate',
 (b->>'created_at')::timestamptz,b->'summary',b->'cases' FROM input ON CONFLICT DO NOTHING;
SELECT count(*) FROM eureka_ops.releases;
SELECT count(*) FROM eureka_ops.eval_runs;
"""+("COMMIT;" if apply else "ROLLBACK;")
    result=kube("exec","-i","deploy/postgres-pvc","--","sh","-ec",
                'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d eureka_alpha_dev',
                data=statement.encode())
    print("committed" if apply else "rolled back", release["build"],result.splitlines())


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("report",type=Path)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    publish(args.report,args.apply)
