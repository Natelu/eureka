import importlib.util
import json
import subprocess
import sys

import pytest


@pytest.fixture(params=["native", "langgraph"])
def run(request, tmp_path):
    engine = request.param
    if engine == "langgraph" and importlib.util.find_spec("langgraph") is None:
        pytest.skip("Use --group runtime-poc to test both engines")

    def invoke(action, *args, code=0):
        proc = subprocess.run(
            [sys.executable, "scripts/e005_runtime.py", engine, str(tmp_path), action, *args],
            capture_output=True, text=True, timeout=20,
        )
        assert proc.returncode == code, proc.stderr
        return json.loads(proc.stdout) if not code else None

    return invoke


def verify(result, state, writes):
    assert (result["status"], result["model_calls"], result["provider_writes"]) == (state, 1, writes)


def test_confirmation_survives_process_restart_and_deduplicates(run):
    verify(run("start"), "WAITING_CONFIRMATION", 0)
    verify(run("start"), "WAITING_CONFIRMATION", 0)
    verify(run("confirm", "--wrong-actor"), "WAITING_CONFIRMATION", 0)
    verify(run("confirm", "--changed-plan"), "WAITING_CONFIRMATION", 0)
    verify(run("confirm", "--wrong-confirmation"), "WAITING_CONFIRMATION", 0)
    verify(run("confirm"), "SUCCEEDED", 1)
    verify(run("confirm"), "SUCCEEDED", 1)


def test_revocation_after_wait_blocks_submission(run):
    verify(run("start"), "WAITING_CONFIRMATION", 0)
    verify(run("revoke"), "WAITING_CONFIRMATION", 0)
    verify(run("confirm"), "WAITING_CONFIRMATION", 0)


def test_exit_after_provider_commit_requires_readback(run):
    verify(run("start"), "WAITING_CONFIRMATION", 0)
    run("confirm", "--fault", "process_loss", code=91)
    verify(run("confirm"), "UNKNOWN", 1)
    verify(run("reconcile", "--no-readback"), "UNKNOWN", 1)
    verify(run("reconcile"), "SUCCEEDED", 1)
    verify(run("confirm"), "SUCCEEDED", 1)


def test_no_provider_evidence_remains_unknown(run):
    verify(run("start"), "WAITING_CONFIRMATION", 0)
    verify(run("confirm", "--fault", "unavailable_before_write"), "UNKNOWN", 0)
    verify(run("reconcile"), "UNKNOWN", 0)
    verify(run("confirm"), "UNKNOWN", 0)
