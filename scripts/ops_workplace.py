"""Paired offline regression using only pinned, reviewed pytest nodes and synthetic fixtures."""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SUITE = Path(__file__).with_name("ops_eval_cases") / "workplace200.json"


def run_nodes():
    import pytest
    import sys as system

    def offline(event, args):
        if event=="socket.connect" and isinstance(args[1],tuple) and args[1][0] in ("127.0.0.1","::1"):
            return  # Windows asyncio implements its wake-up socketpair over loopback.
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise RuntimeError("Network unavailable in offline evaluation")

    system.addaudithook(offline)
    items = json.loads(SUITE.read_text("utf8"))
    results = {}

    class Capture:
        def pytest_runtest_logreport(self, report):
            record = results.setdefault(report.nodeid, {"score":None,"ms":0})
            record["ms"] += round(report.duration * 1000)
            if report.when == "call" and not report.skipped and not hasattr(report,"wasxfail"):
                record["score"] = int(report.passed)
            if report.when != "call" and not report.passed:
                record["score"] = None

    sys.path[:0] = [str(Path.cwd()),str(Path.cwd()/"src")]
    code = pytest.main(["-q","--tb=no","--disable-warnings","--basetemp=.tmp",*items],plugins=[Capture()])
    if code not in (0,1) or set(results)!=set(items):
        raise SystemExit("Incomplete collection")
    Path("result.json").write_text(json.dumps(results),"utf8")


def checkout(root, revision, *paths):
    archive = subprocess.check_output(["git","archive",revision,*paths],cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(root,filter="data")


def run(target, verifier):
    with tempfile.TemporaryDirectory(dir=ROOT/".venv") as tmp:
        checkout(tmp,target,"src","migrations","alembic.ini")
        checkout(tmp,verifier,"tests","pyproject.toml")
        env = {k:v for k,v in os.environ.items() if k.upper() in
               {"PATH","TEMP","TMP","SYSTEMROOT","WINDIR","LANG","USERPROFILE","HOME"}}
        env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",PYTHONUTF8="1")
        subprocess.run([sys.executable,"-I",str(Path(__file__).resolve()),"--child"],
                       check=True,cwd=tmp,env=env,timeout=240)
        return json.loads((Path(tmp)/"result.json").read_text("utf8"))


def report(suite, results, versions, verifier):
    rows = []
    groups = {}
    for index,(node,category) in enumerate(suite.items()):
        row = dict(id=f"case-{index+1:03}",title=category+" · "+node.split("::")[-1],
                   critical=category=="权限安全",category=category)
        for side,result in zip(("baseline","candidate"),results):
            grade = result[node]["score"]
            status = {None:"invalid",1:"pass",0:"fail"}[grade]
            row[side] = dict(score=grade,status=status,attempts=[dict(status=status,
                duration_ms=result[node]["ms"],checks=[dict(id="pytest",passed=bool(grade))] if grade is not None else [])])
        a,b = row["baseline"]["score"],row["candidate"]["score"]
        row["delta"] = {(0,1):"improved",(1,0):"regressed",(1,1):"passed",(0,0):"failed"}.get((a,b),"invalid")
        group = groups.setdefault(category,dict(valid=0,baseline=0,candidate=0,total=0))
        group["total"] += 1
        if None not in (a,b):
            group["valid"] += 1
            group["baseline"] += a
            group["candidate"] += b
        rows.append(row)
    summary = {k:sum(r["delta"]==k for r in rows) for k in ("improved","regressed","failed","passed","invalid")}
    for side in ("baseline","candidate"):
        summary[side+"_passed"] = sum(r[side]["score"]==1 for r in rows)
        summary[side+"_scored"] = sum(r[side]["score"] is not None for r in rows)
    summary.update(total=len(rows),valid=len(rows)-summary["invalid"],groups=groups,
                   critical_blocked=sum(r["critical"] and r["candidate"]["score"]!=1 for r in rows),
                   suite_sha256=hashlib.sha256(json.dumps(suite,sort_keys=True).encode()).hexdigest(),
                   verifier_version=verifier,profile="offline-pytest")
    summary["release_eligible"] = not any(summary[k] for k in ("regressed","invalid","critical_blocked"))
    return dict(run_id=str(uuid4()),suite="workplace-200@1",baseline=versions[0],candidate=versions[1],
                cases=rows,summary=summary,created_at=datetime.now(timezone.utc).isoformat())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    def resolve(rev):
        return subprocess.check_output(["git","rev-parse","--verify","--end-of-options",rev+"^{commit}"],
                                       cwd=ROOT,text=True).strip()
    versions = [resolve(args.baseline),resolve(args.candidate)]
    verifier = versions[0]  # Identical pre-change contracts for both versions.
    if versions[0]==versions[1] or subprocess.check_output(["git","status","--porcelain"],cwd=ROOT):
        raise SystemExit("Require distinct trusted revisions and a clean checkout")
    suite = json.loads(SUITE.read_text("utf8"))
    results = [run(v,verifier) for v in versions]
    output = report(suite,results,versions,verifier)
    args.output.write_text(json.dumps(output,ensure_ascii=False),"utf8")
    print(output["summary"])


if __name__=="__main__":
    if sys.argv[1:]==["--child"]:
        run_nodes()
    else:
        main()
