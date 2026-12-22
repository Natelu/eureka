"""Compare builds against identical synthetic fixtures without replaying production."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
import os
import re
import signal
import subprocess
from tempfile import TemporaryFile
from time import monotonic
from uuid import uuid4

PROTOCOL = 1
VERIFIER_VERSION = "1"
MAX_SUITE_BYTES = 512 * 1024
MAX_EVIDENCE_BYTES = 64 * 1024
MAX_CASES = 50
MAX_CHECKS = 32
_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")
_TARGET = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/@-]{0,159}")
_MISSING = object()


def _unique_mapping(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _reject_constant(_):
    raise ValueError("nonfinite JSON value")


def _finite_float(value):
    result = float(value)
    if not isfinite(result):
        raise ValueError("nonfinite JSON value")
    return result


def load_json(body):
    return json.loads(body, object_pairs_hook=_unique_mapping, parse_constant=_reject_constant,
                      parse_float=_finite_float)


def _identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _path(value):
    return (
        isinstance(value, list) and 0 < len(value) <= 12
        and all(_identifier(x) or type(x) is int and 0 <= x <= 999 for x in value)
    )


def load_suite(path):
    with open(path, "rb") as stream:
        body = stream.read(MAX_SUITE_BYTES + 1)
    _require(len(body) <= MAX_SUITE_BYTES, "suite exceeds maximum size")
    suite = load_json(body)
    _require(type(suite) is dict and set(suite) == {"id", "version", "cases"}, "invalid suite")
    _require(_identifier(suite["id"]) and _identifier(suite["version"]), "invalid suite id/version")
    cases = suite["cases"]
    _require(type(cases) is list and 0 < len(cases) <= MAX_CASES, "invalid case count")
    seen = set()
    for case in cases:
        _require(type(case) is dict and set(case) == {"id", "title", "critical", "input", "checks"},
                 "invalid case shape")
        _require(_identifier(case["id"]) and case["id"] not in seen, "duplicate or invalid case id")
        seen.add(case["id"])
        _require(isinstance(case["title"], str) and 0 < len(case["title"]) <= 120
                 and type(case["critical"]) is bool and type(case["input"]) is dict, "invalid case metadata")
        checks = case["checks"]
        _require(type(checks) is list and 0 < len(checks) <= MAX_CHECKS, "invalid check count")
        check_ids = set()
        for check in checks:
            _require(type(check) is dict and set(check) == {"id", "path", "op", "expected"},
                     "invalid assertion shape")
            _require(_identifier(check["id"]) and check["id"] not in check_ids and _path(check["path"]),
                     "duplicate or invalid assertion id/path")
            check_ids.add(check["id"])
            _require(check["op"] in ("eq", "contains", "le"), "unknown assertion operator")
            _require(check["op"] != "le" or type(check["expected"]) is int, "le requires an integer")
    return suite


def _at(evidence, path):
    value = evidence
    for key in path:
        if isinstance(key, str) and type(value) is dict and key in value:
            value = value[key]
        elif type(key) is int and type(value) is list and key < len(value):
            value = value[key]
        else:
            return _MISSING
    return value


def _same(actual, expected):
    if type(actual) is not type(expected):
        return False
    if type(actual) is dict:
        return actual.keys() == expected.keys() and all(_same(actual[k], expected[k]) for k in actual)
    if type(actual) is list:
        return len(actual) == len(expected) and all(_same(a, b) for a, b in zip(actual, expected))
    return actual == expected


def _judge(evidence, check):
    actual = _at(evidence, check["path"])
    expected = check["expected"]
    if check["op"] == "eq":
        return _same(actual, expected)
    if check["op"] == "le":
        return type(actual) is int and 0 <= actual <= expected
    if type(actual) is list:
        return any(_same(x, expected) for x in actual)
    return type(actual) is str and type(expected) is str and expected in actual


def _child_env():
    # Runner is a trusted CI operator command, not a sandbox. Avoid inheriting
    # production runtime credentials; explicitly provision isolated adapter credentials.
    keep = {"PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "LANG",
            "LC_ALL", "VIRTUAL_ENV"}
    return {key: val for key, val in os.environ.items()
            if key.upper() in keep or key.startswith("EUREKA_EVAL_ADAPTER_")}


def _stop_worker(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    finally:
        proc.wait()


def _observe(command, request, timeout):
    if timeout <= 0:
        return "budget_exhausted", None
    try:
        body = json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        with TemporaryFile() as source, TemporaryFile() as output:
            source.write(body)
            source.seek(0)
            start = monotonic()
            with subprocess.Popen(command, stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                                  env=_child_env(), start_new_session=os.name == "posix") as proc:
                try:
                    while proc.poll() is None:
                        left = timeout - (monotonic() - start)
                        if left <= 0:
                            return "runner_timeout", None
                        if os.fstat(output.fileno()).st_size > MAX_EVIDENCE_BYTES:
                            return "evidence_too_large", None
                        try:
                            proc.wait(timeout=min(left, 0.1))
                        except subprocess.TimeoutExpired:
                            pass
                    if proc.returncode:
                        return "runner_failed", None
                    output.seek(0)
                    raw = output.read(MAX_EVIDENCE_BYTES + 1)
                    if len(raw) > MAX_EVIDENCE_BYTES:
                        return "evidence_too_large", None
                finally:
                    # A trusted adapter should never leave children behind on success either.
                    _stop_worker(proc)
        response = load_json(raw)
    except OSError:
        return "runner_unavailable", None
    except (ValueError, RecursionError):
        return "invalid_evidence", None
    if (type(response) is not dict or type(response.get("protocol")) is not int
            or response["protocol"] != PROTOCOL):
        return "invalid_evidence", None
    status = response.get("status")
    if status in ("environment_error", "product_timeout", "product_failed"):
        return status, None
    if status != "ok" or type(response.get("evidence")) is not dict:
        return "invalid_evidence", None
    return "ok", response["evidence"]


def _attempt(case, command, context, timeout):
    start = monotonic()
    status, evidence = _observe(command, context, timeout)
    checks = []
    score = None
    if status == "ok":
        checks = [{"id": c["id"], "passed": _judge(evidence, c)} for c in case["checks"]]
        score = int(all(c["passed"] for c in checks))
        status = "pass" if score else "fail"
    elif status in ("product_timeout", "product_failed"):
        score = 0
    return {"score": score, "status": status, "duration_ms": round((monotonic() - start) * 1000), "checks": checks}


def _grade(attempts):
    scores = {a["score"] for a in attempts}
    if None in scores:
        return {"score": None, "status": "invalid", "attempts": attempts}
    if len(scores) > 1:
        return {"score": None, "status": "unstable", "attempts": attempts}
    score = scores.pop()
    return {"score": score, "status": "pass" if score else "fail", "attempts": attempts}


def compare(suite, baseline, candidate, command, *, repeats=1, timeout=30, budget=240, profile="local"):
    _require(_identifier(profile), "invalid evaluation profile")
    _require(isinstance(baseline, str) and _TARGET.fullmatch(baseline)
             and isinstance(candidate, str) and _TARGET.fullmatch(candidate), "invalid target identifiers")
    _require(1 <= repeats <= 5 and 0 < timeout <= 180 and 0 < budget <= 1800, "invalid runner budgets")
    _require(type(command) is list and command and all(isinstance(p, str) and p for p in command),
             "an explicit runner argv is required")
    start = monotonic()
    run_id = str(uuid4())
    results = []
    for case in suite["cases"]:
        attempts = {"baseline": [], "candidate": []}
        for repeat in range(1, repeats + 1):
            # Pair adjacent executions and reverse order on alternate repetitions.
            pair = [("baseline", baseline), ("candidate", candidate)]
            for side, target in pair if repeat % 2 else reversed(pair):
                request = {"protocol": PROTOCOL, "run_id": run_id, "suite_id": suite["id"],
                           "suite_version": suite["version"], "case_id": case["id"], "input": case["input"],
                           "side": side, "target": target, "repeat": repeat,
                           "attempt_key": f"{run_id}:{case['id']}:{side}:{repeat}"}
                attempts[side].append(_attempt(case, command, request, min(timeout, budget - (monotonic() - start))))
        before, after = (_grade(attempts[side]) for side in ("baseline", "candidate"))
        statuses = {before["status"], after["status"]}
        if "invalid" in statuses:
            delta = "invalid"
        elif "unstable" in statuses:
            delta = "unstable"
        else:
            delta = {(0, 1): "improved", (1, 0): "regressed", (1, 1): "passed", (0, 0): "failed"}[
                before["score"], after["score"]]
        results.append({"id": case["id"], "title": case["title"], "critical": case["critical"],
                        "delta": delta, "baseline": before, "candidate": after})
    summary = {name: sum(c["delta"] == name for c in results) for name in
               ("improved", "regressed", "passed", "failed", "invalid", "unstable")}
    summary.update(total=len(results), valid=len(results) - summary["invalid"] - summary["unstable"],
                   critical_blocked=sum(c["critical"] and c["candidate"]["score"] != 1 for c in results),
                   repeats=repeats, elapsed_ms=round((monotonic() - start) * 1000), protocol=PROTOCOL,
                   suite_sha256=sha256(json.dumps(suite, ensure_ascii=False, sort_keys=True,
                                                 separators=(",", ":")).encode("utf-8")).hexdigest(),
                   verifier_version=VERIFIER_VERSION, profile=profile, timeout_s=timeout, budget_s=budget)
    for side in ("baseline", "candidate"):
        summary[f"{side}_passed"] = sum(c[side]["score"] == 1 for c in results)
        summary[f"{side}_scored"] = sum(c[side]["score"] is not None for c in results)
    summary["release_eligible"] = not any(summary[k] for k in ("regressed", "invalid", "unstable", "critical_blocked"))
    return {"run_id": run_id, "suite": f"{suite['id']}@{suite['version']}", "baseline": baseline,
            "candidate": candidate, "created_at": datetime.now(timezone.utc).isoformat(), "summary": summary,
            "cases": results}
