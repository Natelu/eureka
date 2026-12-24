import copy
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts import deploy_ops as ops

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "registry.invalid/eureka@sha256:" + "a" * 64
OLD = "registry.invalid/eureka@sha256:" + "b" * 64
ENV = {"KUBE_CONTEXT": "fixture", "NAMESPACE": "eureka-dev",
       "IMAGE_REPOSITORY": "registry.invalid/eureka", "IMAGE_DIGEST": "sha256:" + "a" * 64,
       "APPLY": "1", "TARGET": "all", "RELEASE_NAME": "eureka-v2"}


def deployment(workload):
    name, container, command, probe = workload
    return {
        "metadata": {"name": name, "resourceVersion": "42", "uid": name, "generation": 2},
        "spec": {"replicas": 1, "template": {"spec": {
            "containers": [{"name": container, "command": [command], "image": OLD,
                            "env": [{"name": "CONFIG", "valueFrom": {"secretKeyRef": {
                                "name": "fixture-secret", "key": "config"}}}],
                            "readinessProbe": {"httpGet": {"path": "/health"}} if probe else {},
                            "imagePullPolicy": "IfNotPresent"}],
        }}},
        "status": {"observedGeneration": 2, "updatedReplicas": 1, "availableReplicas": 1},
    }


def fake_cluster(monkeypatch, namespace="eureka-dev", fail_preview=None, fail_rollout=None):
    objects = {w[0]: deployment(w) for w in ops.WORKLOADS[namespace]}
    history = []

    def kube(context, ns, *args):
        assert context == "fixture" and ns == namespace
        action = args[0]
        name = args[2].split("/")[-1]
        history.append((action, name, "--dry-run=server" in args))
        if action == "get":
            return json.dumps(objects[name])
        if action == "patch":
            changes = json.loads(args[args.index("-p") + 1])
            assert [p["op"] for p in changes] == ["test", "test", "test", "replace"]
            assert changes[0]["path"] == "/metadata/resourceVersion"
            assert changes[-1]["path"].endswith("/image")
            if "--dry-run=server" in args:
                if fail_preview == name:
                    raise ops.ReleaseError("dry-run rejected")
            else:
                objects[name]["spec"]["template"]["spec"]["containers"][0]["image"] = changes[-1]["value"]
            return name
        assert action == "rollout"
        if name == fail_rollout:
            raise ops.ReleaseError("not ready")
        return "ready"

    monkeypatch.setattr(ops, "kubectl", kube)
    return objects, history


def test_preview_does_not_mutate(monkeypatch):
    objects, history = fake_cluster(monkeypatch)
    before = copy.deepcopy(objects)
    ops.run("preview", ENV)
    assert objects == before
    assert [i[0] for i in history] == ["get", "patch", "get", "patch"]
    assert all(i[2] for i in history if i[0] == "patch")


def test_real_target_updates_both_only_image(monkeypatch):
    objects, history = fake_cluster(monkeypatch)
    expected = copy.deepcopy(objects)
    for obj in expected.values():
        obj["spec"]["template"]["spec"]["containers"][0]["image"] = IMAGE
    ops.run("apply", ENV)
    assert objects == expected
    assert history[:4] == [("get", "eureka-ops-oa", False),
                           ("patch", "eureka-ops-oa", True),
                           ("get", "eureka-ops-analysis", False),
                           ("patch", "eureka-ops-analysis", True)]
    assert [i[1] for i in history if i[0] == "rollout"] == ["eureka-ops-oa", "eureka-ops-analysis"]


def test_alpha_only_own_console(monkeypatch):
    objects, history = fake_cluster(monkeypatch, "alpha-eureka-dev")
    ops.run("apply", {**ENV, "NAMESPACE": "alpha-eureka-dev"})
    assert {i[1] for i in history} == {"alpha-ops-oa"}
    assert objects["alpha-ops-oa"]["spec"]["template"]["spec"]["containers"][0]["image"] == IMAGE


def test_preflight_failure_prevents_all_writes(monkeypatch):
    objects, history = fake_cluster(monkeypatch, fail_preview="eureka-ops-analysis")
    with pytest.raises(ops.ReleaseError, match="dry-run rejected"):
        ops.run("apply", ENV)
    assert all(i[2] for i in history if i[0] == "patch")


def test_rollout_failure_stops_remaining_updates(monkeypatch):
    _, history = fake_cluster(monkeypatch, fail_rollout="eureka-ops-oa")
    with pytest.raises(ops.ReleaseError, match="not ready"):
        ops.run("apply", ENV)
    assert ("patch", "eureka-ops-analysis", False) not in history


@pytest.mark.parametrize("env", [{"NAMESPACE": "other"}, {"IMAGE_DIGEST": "latest"},
                                {"APPLY": "0"}, {"TARGET": "business"}, {"TARGET": "ops"}])
def test_invalid_apply_never_calls_cluster(monkeypatch, env):
    def unexpected(*args):
        pytest.fail("kubectl called")
    monkeypatch.setattr(ops, "kubectl", unexpected)
    with pytest.raises(ops.ReleaseError):
        ops.run("apply", {**ENV, **env})


def test_same_image_verified_without_mutating(monkeypatch):
    objects, history = fake_cluster(monkeypatch)
    for obj in objects.values():
        obj["spec"]["template"]["spec"]["containers"][0]["image"] = IMAGE
    ops.run("apply", ENV)
    assert all(i[2] for i in history if i[0] == "patch")
    assert sum(i[0] == "rollout" for i in history) == 2


def test_wrong_container_and_never_pull_rejected(monkeypatch):
    objects, history = fake_cluster(monkeypatch)
    objects["eureka-ops-oa"]["spec"]["template"]["spec"]["containers"][0]["imagePullPolicy"] = "Never"
    with pytest.raises(ops.ReleaseError, match="Never"):
        ops.run("preview", ENV)
    assert all(i[0] == "get" for i in history)


def bash_command():
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            bash = Path(git).parents[1] / "bin" / "bash.exe"
            if bash.is_file():
                return [str(bash), "-o", "igncr"]
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("Bash missing")
    return [bash]


@pytest.mark.parametrize(("target", "apply", "schema", "helm_failure", "expected"), [
    ("business", "1", "0", "0", ["helm-preview", "helm-apply"]),
    ("all", "0", "0", "0", ["ops-preview", "helm-preview"]),
    ("all", "1", "0", "0", ["ops-preview", "helm-preview", "helm-apply", "smoke", "smoke", "ops-apply"]),
    ("all", "1", "0", "1", ["ops-preview", "helm-preview", "helm-apply"]),
    ("all", "1", "0", "smoke", ["ops-preview", "helm-preview", "helm-apply", "smoke"]),
    ("ops", "0", "0", "0", ["ops-preview"]),
    ("ops", "1", "1", "0", ["ops-preview", "ops-apply"]),
    ("ops", "1", "0", "0", []),
    ("invalid", "1", "0", "0", []),
])
def test_shell_entrypoint(tmp_path, target, apply, schema, helm_failure, expected):
    # No real Helm, kubectl, Docker or database are invoked.
    log = tmp_path / "calls.txt"
    log.touch()
    stub_helm = tmp_path / "helm"
    stub_helm.write_text(
        '#!/bin/bash\nif [[ "$*" == *--dry-run* ]]; then echo helm-preview >> "$CALLS"; echo "{}"; '
        'else echo helm-apply >> "$CALLS"; if [[ "$FAIL_HELM" == 1 ]]; then exit 1; fi; fi\n',
        encoding="utf-8", newline="\n")
    stub_python = tmp_path / "python3"
    stub_python.write_text(
        '#!/bin/bash\nif [[ "$1" == scripts/deploy_ops.py ]]; then echo "ops-$2" >> "$CALLS"; '
        'else cat >/dev/null; fi\n', encoding="utf-8", newline="\n")
    stub_kube = tmp_path / "kubectl"
    stub_kube.write_text('#!/bin/bash\necho smoke >> "$CALLS"; if [[ "$FAIL_HELM" == smoke ]]; then exit 1; fi; echo "{}"\n',
                         encoding="utf-8", newline="\n")
    for path in (stub_helm, stub_python, stub_kube):
        path.chmod(0o755)
    result = subprocess.run(
        [*bash_command(), "scripts/deploy.sh"], cwd=ROOT,
        env={**os.environ, **ENV, "TARGET": target, "APPLY": apply,
             "OPS_SCHEMA_COMPATIBLE": schema, "CALLS": log.as_posix(),
             "FAIL_HELM": helm_failure, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]},
        capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert log.read_text().splitlines() == expected, result.stderr
    assert (result.returncode == 0) == (bool(expected) and helm_failure == "0")
