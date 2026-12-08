import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="Helm CLI is required")


@pytest.mark.parametrize("mode", ["default", "registry", "preloaded"])
def test_image_placement_applies_to_each_process_and_migration(tmp_path, mode):
    values = tmp_path / "runtime.yaml"
    values.write_text("installationSecretName: fixture-install\nruntime:\n  bot: true\n  worker: true\n")
    env = {
        **os.environ,
        "KUBE_CONTEXT": "fixture-context",
        "NAMESPACE": "fixture-namespace",
        "IMAGE_REPOSITORY": "registry.invalid/eureka",
        "IMAGE_DIGEST": "sha256:" + "a" * 64,
        "DEPLOY_VALUES": str(values),
        "MIGRATION_SECRET_NAME": "fixture-migration-db",
        "IMAGE_PULL_SECRET_NAME": "fixture-read-only-registry" if mode != "default" else "",
        "PRELOADED_IMAGE_NODE": "fixture-local-node" if mode == "preloaded" else "",
        "APPLY": "0",
    }
    expected = {"deploy": ("api", "bot", "worker"), "migrate": ("migrate",)}
    for script, names in expected.items():
        rendered = subprocess.run([ROOT / "scripts" / f"{script}.sh"], env={**env, "APPLY": "template" if script == "deploy" else "0"}, text=True, check=True,
                                  capture_output=True, timeout=15).stdout
        for name in names:
            assert f"- name: {name}\n" in rendered
        assert rendered.count("imagePullSecrets:") == (len(names) if mode == "registry" else 0)
        assert rendered.count('name: "fixture-read-only-registry"') == (len(names) if mode == "registry" else 0)
        assert rendered.count('kubernetes.io/hostname: "fixture-local-node"') == (
            len(names) if mode == "preloaded" else 0
        )
        assert rendered.count("imagePullPolicy: IfNotPresent") == (0 if mode == "preloaded" else len(names))
        assert rendered.count("imagePullPolicy: Never") == (len(names) if mode == "preloaded" else 0)
        assert rendered.count(f'image: "{env["IMAGE_REPOSITORY"]}@{env["IMAGE_DIGEST"]}"') == len(names)


def test_registration_job_uses_only_the_approved_binding_and_database_refs(monkeypatch):
    values = {
        "KUBE_CONTEXT": "fixture-context", "NAMESPACE": "fixture-namespace",
        "IMAGE_REPOSITORY": "registry.invalid/eureka", "IMAGE_DIGEST": "sha256:" + "a" * 64,
        "MIGRATION_SECRET_NAME": "fixture-db-owner", "INSTALLATION_SECRET_NAME": "fixture-install",
        "IMAGE_PULL_SECRET_NAME": "fixture-read-only-registry", "PRELOADED_IMAGE_NODE": "", "APPLY": "0",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    script = ROOT / "scripts" / "migrate.sh"
    rendered = subprocess.run([script, "--register-installation"], text=True, check=True,
                              capture_output=True, timeout=15).stdout
    assert "generateName: eureka-v2-register-" in rendered
    assert '"-m", "eureka.apps.register_installation"' in rendered
    assert 'name: "fixture-db-owner"' in rendered
    assert rendered.count('name: "fixture-install"') == 2
    assert "key: DATABASE_URL" in rendered
    assert "key: DINGTALK_TENANT_ID" in rendered
    assert "key: DINGTALK_INSTALLATION_ID" in rendered
    assert "DINGTALK_CLIENT_SECRET" not in rendered
    assert "EUREKA_CREDENTIAL_KEY" not in rendered
    assert 'name: "fixture-read-only-registry"' in rendered


def test_grant_job_uses_the_owner_connection_and_existing_runtime_role(monkeypatch):
    env = {
        "KUBE_CONTEXT": "fixture-context", "NAMESPACE": "fixture-namespace",
        "IMAGE_REPOSITORY": "registry.invalid/eureka", "IMAGE_DIGEST": "sha256:" + "a" * 64,
        "MIGRATION_SECRET_NAME": "fixture-db-owner", "RUNTIME_DATABASE_ROLE": "fixture-login", "APPLY": "0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    rendered = subprocess.run([ROOT / "scripts" / "migrate.sh", "--grant-runtime"], text=True, check=True,
                              capture_output=True, timeout=15).stdout
    assert "generateName: eureka-v2-grant-" in rendered
    assert '"-m", "eureka.apps.grant_runtime"' in rendered
    assert 'name: "fixture-db-owner"' in rendered
    assert 'name: EUREKA_DATABASE_RUNTIME_ROLE' in rendered
    assert 'value: "fixture-login"' in rendered
    assert 'key: DATABASE_URL' in rendered
    assert 'key: DINGTALK_TENANT_ID' not in rendered


def test_runtime_database_secret_is_independent_of_installation_secret():
    rendered = subprocess.run([
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set", "runtime.bot=true,runtime.worker=true,oauth.enabled=true",
        "--set-string", "installationSecretName=fixture-install,oauth.secretName=fixture-oauth",
        "--set-string", "runtime.databaseSecretName=fixture-runtime-database",
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    assert rendered.count('name: "fixture-runtime-database"') == 3
    assert rendered.count('key: DATABASE_URL') == 3
    assert rendered.count('name: "fixture-install"') == 16
    assert rendered.count('key: EUREKA_PRIVATE_MEMBERS') == 1


@pytest.mark.parametrize("kind", ["calendar", "todo", "document"])
def test_office_pilot_is_opt_in_and_does_not_send_oauth_key_to_bot(kind):
    render = [
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ]
    default_render = subprocess.run(render, text=True, check=True, capture_output=True, timeout=15)
    assert f"EUREKA_{kind.upper()}_PILOT" not in default_render.stdout
    incomplete = subprocess.run(render + ["--set", f"{kind}Pilot.enabled=true"],
                                text=True, capture_output=True, timeout=15)
    assert incomplete.returncode and "requires oauth.enabled" in incomplete.stderr
    rendered = subprocess.run(render + [
        "--set", f"runtime.bot=true,runtime.worker=true,oauth.enabled=true,{kind}Pilot.enabled=true",
        "--set-string", "installationSecretName=fixture-install,oauth.secretName=fixture-oauth",
        "--set-string", f"{kind}Pilot.secretName=fixture-pilot",
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    bot = next(doc for doc in rendered.split("\n---\n") if "name: fixture-bot\n" in doc)
    worker = next(doc for doc in rendered.split("\n---\n") if "name: fixture-worker\n" in doc)
    assert "EUREKA_CREDENTIAL_KEY" not in bot
    assert "EUREKA_CREDENTIAL_KEY" in worker
    for workload in (bot, worker):
        assert 'name: "fixture-pilot"' in workload
        assert f"key: EUREKA_{kind.upper()}_PILOT_KEY" in workload
        assert f"key: EUREKA_{kind.upper()}_PILOT_ACTOR" in workload
        if kind == "document":
            assert "key: EUREKA_DOCUMENT_PILOT_WORKSPACE" in workload


def test_failed_release_preview_prevents_upgrade(tmp_path):
    helm = tmp_path / "helm"
    calls = tmp_path / "calls"
    helm.write_text('#!/bin/sh\necho "$@" >> "$CALLS"\nexit 1\n')
    helm.chmod(0o755)
    result = subprocess.run([ROOT / "scripts/deploy.sh"], env={
        **os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CALLS": str(calls),
        "KUBE_CONTEXT": "fixture", "NAMESPACE": "fixture", "RELEASE_NAME": "custom",
        "IMAGE_REPOSITORY": "registry.invalid/test", "IMAGE_DIGEST": "sha256:" + "a" * 64,
        "APPLY": "1",
    }, capture_output=True)
    assert result.returncode
    [preview] = calls.read_text().splitlines()
    assert "upgrade --install custom " in preview
    assert "--dry-run=server" in preview and "--reset-then-reuse-values" in preview


def test_dws_mcp_is_opt_in_and_worker_only():
    render = [
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ]
    default_render = subprocess.run(render, text=True, check=True, capture_output=True, timeout=15)
    assert "EUREKA_DWS_MCP" not in default_render.stdout
    incomplete = subprocess.run(render + ["--set", "dwsMcp.enabled=true"],
                                text=True, capture_output=True, timeout=15)
    assert incomplete.returncode and "dwsMcp.enabled requires oauth.enabled" in incomplete.stderr
    rendered = subprocess.run(render + [
        "--set", "runtime.bot=true,runtime.worker=true,oauth.enabled=true,dwsMcp.enabled=true",
        "--set-string", "installationSecretName=fixture-install,oauth.secretName=fixture-oauth",
        "--set-string", "dwsMcp.secretName=fixture-dws-mcp",
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    docs = rendered.split("\n---\n")
    api = next(doc for doc in docs if "name: fixture-api\n" in doc)
    bot = next(doc for doc in docs if "name: fixture-bot\n" in doc)
    worker = next(doc for doc in docs if "name: fixture-worker\n" in doc)
    assert "EUREKA_DWS_MCP" not in api
    assert "EUREKA_DWS_MCP" not in bot
    assert "EUREKA_DWS_MCP_ENABLED" in worker
    assert 'name: "fixture-dws-mcp"' in worker
    assert "key: EUREKA_DWS_MCP_ACTORS" in worker
    assert "key: EUREKA_DWS_MCP_TODO_URL" in worker


def test_agent_loop_is_opt_in_and_worker_only():
    render = [
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ]
    default_render = subprocess.run(render, text=True, check=True, capture_output=True, timeout=15)
    assert "EUREKA_AGENT_LOOP" not in default_render.stdout
    incomplete = subprocess.run(render + ["--set", "agentLoop.enabled=true"],
                                text=True, capture_output=True, timeout=15)
    assert incomplete.returncode and "agentLoop.enabled requires model.askEnabled" in incomplete.stderr
    rendered = subprocess.run(render + [
        "--set", "runtime.bot=true,runtime.worker=true,oauth.enabled=true,oauth.selfProfile=true",
        "--set", "model.askEnabled=true,agentLoop.enabled=true",
        "--set-string", "installationSecretName=fixture-install,oauth.secretName=fixture-oauth",
        "--set-string", "model.questionSecretName=fixture-q,model.providerSecretName=fixture-m",
        "--set-string", "agentLoop.secretName=fixture-loop",
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    docs = rendered.split("\n---\n")
    api = next(doc for doc in docs if "name: fixture-api\n" in doc)
    bot = next(doc for doc in docs if "name: fixture-bot\n" in doc)
    worker = next(doc for doc in docs if "name: fixture-worker\n" in doc)
    assert "EUREKA_AGENT_LOOP" not in api
    assert "EUREKA_AGENT_LOOP" not in bot
    assert "EUREKA_AGENT_LOOP_ENABLED" in worker
    assert 'name: "fixture-loop"' in worker
    assert "key: EUREKA_AGENT_LOOP_ACTORS" in worker
