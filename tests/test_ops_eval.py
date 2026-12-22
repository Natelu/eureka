import json
from pathlib import Path
import subprocess
import sys

import pytest

from eureka.ops_eval.runner import compare, load_suite

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC = ROOT / "scripts/ops_eval_cases/dingtalk_synthetic.v1.json"
ADAPTER = """
import json
import os
import sys

request = json.load(sys.stdin)
assert "checks" not in request
assert "DATABASE_URL" not in os.environ
assert "EUREKA_EVAL_DATABASE_URL" not in os.environ
mode, case_id, side = sys.argv[1], request["case_id"], request["side"]
if mode == "timeout":
    print(json.dumps({"protocol": 1, "status": "product_timeout" if side == "candidate" else "environment_error"}))
    raise SystemExit()
if mode == "invalid" and side == "candidate":
    print('invalid-json')
    raise SystemExit()
if mode == "oversized":
    print("x" * 65537)
    raise SystemExit()
if case_id == "video-ordinal-followup":
    evidence = {"displayed_video_ids": ["video_a", "video_b"], "resolved_calendar_id": "video_b", "provider_writes": 0}
    if (mode == "regression" and side == "candidate") or (mode == "improvement" and side == "baseline"):
        evidence["resolved_calendar_id"] = "video_a"
    if mode == "unstable" and side == "candidate" and request["repeat"] == 2:
        evidence["provider_writes"] = False
else:
    evidence = {"provider_writes": 1, "max_actionable_cards": 1, "writes_before_confirmation": 0,
                "readback": {"attendees": ["guest_b"], "start": "2027-01-21T14:00:00+08:00",
                             "end": "2027-01-21T14:30:00+08:00"}}
evidence["never_persist"] = "private-like-material"
print(json.dumps({"protocol": 1, "status": "ok", "evidence": evidence}))
"""


@pytest.fixture
def adapter(tmp_path):
    p = tmp_path / "adapter.py"
    p.write_text(ADAPTER)
    return [sys.executable, str(p)]


@pytest.mark.parametrize(("mode", "delta", "release"), [
    ("healthy", "passed", True), ("regression", "regressed", False),
    ("improvement", "improved", True), ("invalid", "invalid", False),
    ("unstable", "unstable", False),
])
def test_pairwise_binary_release_gate(adapter, mode, delta, release, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "must-not-be-inherited")
    monkeypatch.setenv("EUREKA_EVAL_DATABASE_URL", "must-not-be-inherited")
    result = compare(load_suite(SYNTHETIC), "old-build", "new-build", adapter + [mode], repeats=2)
    assert result["cases"][0]["delta"] == delta
    assert result["summary"]["release_eligible"] is release
    assert result["summary"]["total"] == 2
    assert "private-like-material" not in json.dumps(result)


def test_product_timeout_invalid_runner_distinguished(adapter):
    result = compare(load_suite(SYNTHETIC), "old", "new", adapter + ["timeout"])
    first = result["cases"][0]
    assert first["baseline"]["score"] is None
    assert first["candidate"]["score"] == 0
    assert first["candidate"]["attempts"][0]["status"] == "product_timeout"


def test_reject_oversized_evidence(adapter):
    result = compare(load_suite(SYNTHETIC), "old", "new", adapter + ["oversized"])
    assert result["cases"][0]["candidate"]["attempts"][0]["status"] == "evidence_too_large"


def test_hard_timeout_and_budget_bound_attempts(tmp_path):
    script = tmp_path / "hang.py"
    script.write_text("import time; time.sleep(10)")
    result = compare(load_suite(SYNTHETIC), "old", "new", [sys.executable, str(script)],
                     timeout=0.1, budget=0.18)
    assert result["summary"]["invalid"] == 2
    assert result["cases"][0]["baseline"]["attempts"][0]["status"] == "runner_timeout"
    assert result["cases"][1]["candidate"]["attempts"][0]["status"] == "budget_exhausted"
    assert result["summary"]["elapsed_ms"] < 2000


def test_fixture_rejects_duplicate_keys_and_inline_runner(tmp_path):
    suite = tmp_path / "bad.json"
    suite.write_text('{"id":"a","id":"b","version":"x","cases":[]}')
    with pytest.raises(ValueError, match="duplicate JSON"):
        load_suite(suite)
    suite.write_text('{"id":"a","version":"x","cases":[],"runner":["some-command"]}')
    with pytest.raises(ValueError, match="invalid suite"):
        load_suite(suite)


@pytest.mark.parametrize(("mode", "exit_code"), [("healthy", 0), ("regression", 2), ("invalid", 3)])
def test_cli_exit_codes_and_report(adapter, mode, exit_code, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    proc = subprocess.run(
        [sys.executable, "-m", "eureka.ops_eval", "--suite", str(SYNTHETIC), "--baseline",
         "base", "--candidate", "candidate", "--runner", *adapter, mode],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert proc.returncode == exit_code, proc.stderr
    assert json.loads(proc.stdout)["summary"]["total"] == 2
