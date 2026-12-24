"""Roll out already-provisioned Ops workloads without changing their configuration."""
import json
import os
import re
import subprocess
import sys

# Explicit namespace mapping: never update the cross-namespace identity bridge.
WORKLOADS = {
    "eureka-dev": (
        ("eureka-ops-oa", "console", "eureka.ops.oa:create", True),
        ("eureka-ops-analysis", "analysis", "eureka.ops.analysis", False),
    ),
    "alpha-eureka-dev": (
        ("alpha-ops-oa", "console", "eureka.ops.oa:create", True),
    ),
}


class ReleaseError(RuntimeError):
    pass


def target(environ):
    context = environ.get("KUBE_CONTEXT")
    namespace = environ.get("NAMESPACE")
    repository = environ.get("IMAGE_REPOSITORY", "")
    digest = environ.get("IMAGE_DIGEST", "")
    if not context or namespace not in WORKLOADS:
        raise ReleaseError("Set an explicit context and a supported Ops namespace")
    if not re.fullmatch(r"[a-z0-9._:/-]+", repository) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", digest
    ):
        raise ReleaseError("Expected approved repository and immutable digest")
    return context, namespace, f"{repository}@{digest}"


def kubectl(context, namespace, *args):
    try:
        result = subprocess.run(
            ["kubectl", "--context", context, "-n", namespace,
             "--request-timeout", "30s", *args],
            capture_output=True, text=True, encoding="utf-8", timeout=330,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReleaseError(f"kubectl {args[0]} could not complete") from exc
    if result.returncode:
        # Kubernetes errors may contain manifests; avoid dumping credentials.
        raise ReleaseError(f"kubectl {args[0]} failed in {namespace}; inspect the target rollout")
    return result.stdout


def inspect(name, container, command, probe, obj):
    spec = obj["spec"]
    if obj["metadata"]["name"] != name or spec.get("replicas", 1) < 1:
        raise ReleaseError(f"{name}: unexpected or suspended workload")
    containers = spec["template"]["spec"]["containers"]
    matches = [(i, c) for i, c in enumerate(containers) if c["name"] == container]
    if len(matches) != 1:
        raise ReleaseError(f"{name}: expected container {container}")
    idx, item = matches[0]
    if command not in item.get("command", []) + item.get("args", []):
        raise ReleaseError(f"{name}: unexpected startup command")
    if item.get("imagePullPolicy") == "Never":
        raise ReleaseError(f"{name}: imagePullPolicy Never is incompatible with registry rollout")
    if probe and not item.get("readinessProbe", {}).get("httpGet", {}).get("path"):
        raise ReleaseError(f"{name}: expected HTTP readiness probe")
    return idx, item


def plan(context, namespace, image, workload):
    name, container, command, probe = workload
    obj = json.loads(kubectl(context, namespace, "get", "deployment", name, "-o", "json"))
    idx, item = inspect(name, container, command, probe, obj)
    prefix = f"/spec/template/spec/containers/{idx}"
    patch = [
        {"op": "test", "path": "/metadata/resourceVersion",
         "value": obj["metadata"]["resourceVersion"]},
        {"op": "test", "path": f"{prefix}/name", "value": container},
        {"op": "test", "path": f"{prefix}/image", "value": item["image"]},
        {"op": "replace", "path": f"{prefix}/image", "value": image},
    ]
    return name, obj["metadata"]["uid"], item["image"], patch


def patch_image(context, namespace, name, patch, dry_run):
    args = ["patch", "deployment", name, "--type=json", "-p", json.dumps(patch), "-o", "name"]
    if dry_run:
        args.append("--dry-run=server")
    kubectl(context, namespace, *args)


def run(mode, environ):
    context, namespace, image = target(environ)
    if mode not in ("preview", "apply"):
        raise ReleaseError("Expected preview or apply")
    if mode == "apply":
        if environ.get("APPLY") != "1" or environ.get("TARGET") not in ("all", "ops"):
            raise ReleaseError("Ops apply requires APPLY=1 and TARGET=all or ops")
        if environ["TARGET"] == "ops" and environ.get("OPS_SCHEMA_COMPATIBLE") != "1":
            raise ReleaseError("Ops-only apply requires verified schema compatibility")
    workloads = WORKLOADS[namespace]
    plans = []
    # Preflight all targets before changing any. Re-plan at apply time after Helm.
    for workload in workloads:
        name, uid, old_image, patch = plan(context, namespace, image, workload)
        print(f"{namespace}/{name}: {old_image} -> {image}", flush=True)
        patch_image(context, namespace, name, patch, dry_run=True)
        plans.append((workload, name, uid, old_image, patch))
    if mode == "preview":
        print("Ops preview only; no changes.", flush=True)
        return

    for workload, name, uid, old_image, patch in plans:
        # A JSON Patch resourceVersion test prevents overwriting a concurrent change.
        if old_image != image:
            patch_image(context, namespace, name, patch, dry_run=False)
        kubectl(context, namespace, "rollout", "status", f"deployment/{name}", "--timeout=5m")
        obj = json.loads(kubectl(context, namespace, "get", "deployment", name, "-o", "json"))
        _, item = inspect(*workload, obj)
        status = obj.get("status", {})
        replicas = obj["spec"].get("replicas", 1)
        if (obj["metadata"]["uid"] != uid or item["image"] != image
                or status.get("observedGeneration", 0) < obj["metadata"]["generation"]
                or status.get("updatedReplicas", 0) != replicas
                or status.get("availableReplicas", 0) != replicas):
            raise ReleaseError(f"{name}: target image or rollout readiness not verified")
        print(f"{namespace}/{name}: target image ready ({replicas}/{replicas})", flush=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ReleaseError("Usage: deploy_ops.py preview|apply")
        run(sys.argv[1], os.environ)
    except (ReleaseError, KeyError, ValueError, TypeError) as exc:
        # Malformed deployment responses fail closed without printing internal config.
        print(str(exc) if isinstance(exc, ReleaseError) else "Unexpected Ops deployment response",
              file=sys.stderr)
        sys.exit(1)
