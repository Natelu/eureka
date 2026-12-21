#!/usr/bin/env python3
"""CLI-only adapter for real Eureka local tests (fixed cases, synthetic dependencies)."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

TESTS = {
    "local-video-gateway": "tests/test_video_meetings.py::test_read_video_meeting_join_info_via_gateway",
    "local-calendar-confirmation": (
        "tests/test_inbox_postgres.py::test_interactive_confirmation_card_lifecycle_and_security"
    ),
    "local-calendar-readback": (
        "tests/test_inbox_postgres.py::test_natural_language_write_proposals_reuse_confirmation_and_readback_ledgers"
        "[calendar_confirmed]"
    ),
}


def run(args, request):
    if (request.get("protocol") != 1 or request.get("suite_id") != "eureka-local-contracts"
            or request.get("suite_version") != "1" or request.get("input") != {}):
        return "environment_error", None
    test = TESTS.get(request.get("case_id"))
    checkout = {"baseline": args.baseline_dir, "candidate": args.candidate_dir}.get(request.get("side"))
    if test is None or checkout is None:
        return "environment_error", None
    # Tests must not inherit settings that point at a real cluster or credentials.
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"PATH", "HOME", "LANG", "TMP", "TMPDIR", "TEMP", "SYSTEMROOT", "WINDIR", "USERPROFILE"}}
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, env=env, timeout=5, text=True).strip()
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=checkout, env=env, timeout=5,
    )
    if dirty or request.get("target") != sha:
        return "environment_error", None
    with TemporaryDirectory(prefix="eureka-eval-") as dir_name:
        report = Path(dir_name, "case.xml")
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", test, f"--junitxml={report}"], cwd=checkout, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )
        records = ET.parse(report).getroot().findall(".//testcase")
        if (proc.returncode not in {0, 1} or len(records) != 1 or records[0].find("error") is not None
                or records[0].find("skipped") is not None):
            return "environment_error", None
        return "ok", {"passed": proc.returncode == 0 and records[0].find("failure") is None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", required=True, type=Path)
    parser.add_argument("--candidate-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        status, evidence = run(args, json.loads(sys.stdin.read(512 * 1024)))
    except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError, ET.ParseError):
        status, evidence = "environment_error", None
    print(json.dumps({"protocol": 1, "status": status, "evidence": evidence}, separators=(",", ":")))


if __name__ == "__main__":
    main()
