import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="Helm CLI is required")


def _run(args, **kwargs):
    if os.name == "nt" and (str(args[0]).endswith(".sh") or args[0] == "/bin/sh"):
        git = shutil.which("git")
        git_bash = Path(git).parents[1] / "bin" / "bash.exe" if git else None
        bash = git_bash if git_bash and git_bash.is_file() else shutil.which("bash")
        args = [bash, "-o", "igncr", *(args[1:] if args[0] == "/bin/sh" else args)]
        if kwargs.get("text"):
            kwargs["encoding"] = "utf-8"
    return subprocess.run(args, **kwargs)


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
        "RUNTIME_DATABASE_ROLE": "fixture_runtime",
        "IMAGE_PULL_SECRET_NAME": "fixture-read-only-registry" if mode != "default" else "",
        "PRELOADED_IMAGE_NODE": "fixture-local-node" if mode == "preloaded" else "",
        "APPLY": "0",
    }
    expected = {"deploy": ("api", "bot", "worker", "migrate"), "migrate": ("migrate",)}
    for script, names in expected.items():
        rendered = _run([ROOT / "scripts" / f"{script}.sh"], env={**env, "APPLY": "template" if script == "deploy" else "0"}, text=True, check=True,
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


def _release_template(values, owner="", role=""):
    return _run([ROOT / "scripts/deploy.sh"], env={
        **os.environ, "APPLY": "template", "KUBE_CONTEXT": "fixture", "NAMESPACE": "fixture",
        "RELEASE_NAME": "custom", "IMAGE_REPOSITORY": "registry.invalid/test",
        "IMAGE_DIGEST": "sha256:" + "a" * 64, "DEPLOY_VALUES": str(values),
        "MIGRATION_SECRET_NAME": owner, "RUNTIME_DATABASE_ROLE": role,
    }, text=True, capture_output=True, timeout=15)


def test_release_requires_migration_config_only_for_database_workloads(tmp_path):
    values = tmp_path / "values.yaml"
    values.write_text("{}")
    result = _release_template(values)
    assert result.returncode == 0 and "kind: Job" not in result.stdout
    for workload in ("runtime: {worker: true}", "runtime: {bot: true}",
                     "oauth: {enabled: true, secretName: fixture-oauth}"):
        values.write_text(f"installationSecretName: fixture\n{workload}\n")
        assert "migration.secretName is required" in _release_template(values).stderr
        assert "migration.runtimeRole is required" in _release_template(values, "owner").stderr


def test_release_hook_upgrades_0028_and_grants_worker_access(tmp_path, monkeypatch):
    import psycopg
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    pgserver = pytest.importorskip("pgserver")
    values = tmp_path / "values.yaml"
    values.write_text("installationSecretName: fixture\nruntime: {worker: true}\n")
    result = _release_template(values, "fixture-owner", "fixture_runtime")
    assert result.returncode == 0, result.stderr
    hook = next(doc for doc in result.stdout.split("\n---") if "kind: Job\n" in doc)
    assert "name: custom-db-upgrade" in hook
    assert "helm.sh/hook: pre-install,pre-upgrade" in hook
    assert 'command: ["/app/.venv/bin/python", "-m", "migrations.upgrade", "--grant-runtime"]' in hook
    assert result.stdout.count('name: "fixture-owner"') == 1
    assert 'name: "fixture-owner"' in hook and 'value: "fixture_runtime"' in hook
    upgrade = [sys.executable, "-m", "migrations.upgrade", "--grant-runtime"]

    server = pgserver.get_server(tmp_path / "db", cleanup_mode="stop")
    try:
        monkeypatch.setenv("DATABASE_URL", server.get_uri())
        monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
        monkeypatch.setenv("EUREKA_DATABASE_RUNTIME_ROLE", "fixture_runtime")
        config = Config("alembic.ini")
        command.upgrade(config, "0028_todo_read_reply")
        history = "00000000-0000-4000-8000-000000000001"
        with psycopg.connect(server.get_uri()) as conn:
            conn.execute("INSERT INTO installations (tenant_id, installation_id, active) VALUES ('T','I',true)")
            conn.execute("""
                INSERT INTO event_inbox
                    (tenant_id, installation_id, event_key, actor_ref, conversation_ref, conversation_kind, command)
                VALUES ('T','I','historical','A','dm-A','private','help')
            """)
            conn.execute("""
                INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status)
                VALUES ('T','I','historical',%s,'SUCCEEDED')
            """, (history,))
            conn.execute("""
                INSERT INTO reply_outbox
                    (tenant_id, installation_id, task_id, template, destination_ref, conversation_kind, delivery_status)
                VALUES ('T','I',%s,'help_v1','A','private','ACCEPTED')
            """, (history,))
        # Grant failure must roll back the upgrade.
        failed = _run(upgrade, capture_output=True, text=True)
        assert failed.returncode and "Runtime role is missing" in failed.stderr
        with psycopg.connect(server.get_uri(), autocommit=True) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
                "0028_todo_read_reply",
            )
            conn.execute("CREATE ROLE fixture_runtime LOGIN")
            for _ in range(2):
                _run(upgrade, check=True, capture_output=True)
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
                ScriptDirectory.from_config(config).get_current_head(),
            )
            conn.execute("SET ROLE fixture_runtime")
            assert conn.execute("""
                SELECT t.status, t.accepted_read_card, o.delivery_status, o.accepted_at
                FROM tasks t JOIN reply_outbox o USING (tenant_id, installation_id, task_id)
                WHERE t.task_id=%s
            """, (history,)).fetchone() == ("SUCCEEDED", None, "ACCEPTED", None)
            conn.execute("UPDATE tasks SET accepted_read_card='calendar' WHERE task_id=%s", (history,))
            conn.execute("UPDATE reply_outbox SET accepted_at=clock_timestamp() WHERE task_id=%s", (history,))
            conn.execute("DELETE FROM eureka_secrets.contact_read_replies WHERE expires_at < now()")
            conn.execute("DELETE FROM eureka_secrets.calendar_context WHERE expires_at < now()")
            conn.execute("""
                UPDATE eureka_secrets.agent_model_steps SET observation_started=true WHERE false
            """)
            conn.execute("""
                UPDATE eureka_secrets.agent_model_steps SET calendar_context_task_id=NULL WHERE false
            """)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("ALTER TABLE eureka_secrets.contact_read_replies ADD COLUMN extra text")
        # A migration error must stop the job before grant_runtime starts.
        monkeypatch.setenv("DATABASE_URL", "invalid")
        failed = _run(upgrade, capture_output=True, text=True)
        assert failed.returncode and "Missing or invalid migration configuration" in failed.stderr
    finally:
        server.cleanup()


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
    rendered = _run([script, "--register-installation"], text=True, check=True,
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
    rendered = _run([ROOT / "scripts" / "migrate.sh", "--grant-runtime"], text=True, check=True,
                              capture_output=True, timeout=15).stdout
    assert "generateName: eureka-v2-grant-" in rendered
    assert '"-m", "eureka.apps.grant_runtime"' in rendered
    assert 'name: "fixture-db-owner"' in rendered
    assert 'name: EUREKA_DATABASE_RUNTIME_ROLE' in rendered
    assert 'value: "fixture-login"' in rendered
    assert 'key: DATABASE_URL' in rendered
    assert 'key: DINGTALK_TENANT_ID' not in rendered


def test_runtime_database_secret_is_independent_of_installation_secret():
    rendered = _run([
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set", "runtime.bot=true,runtime.worker=true,oauth.enabled=true",
        "--set-string", "installationSecretName=fixture-install,oauth.secretName=fixture-oauth",
        "--set-string", "runtime.databaseSecretName=fixture-runtime-database",
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    assert rendered.count('name: "fixture-runtime-database"') == 3
    assert rendered.count('key: DATABASE_URL') == 3
    assert rendered.count('name: "fixture-install"') == 15
    assert "EUREKA_PRIVATE_MEMBERS" not in rendered


@pytest.mark.parametrize("kind", ["calendar", "todo"])
def test_office_pilot_is_opt_in_and_does_not_send_oauth_key_to_bot(kind):
    render = [
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ]
    default_render = _run(render, text=True, check=True, capture_output=True, timeout=15)
    assert f"EUREKA_{kind.upper()}_PILOT" not in default_render.stdout
    incomplete = _run(render + ["--set", f"{kind}Pilot.enabled=true"],
                                text=True, capture_output=True, timeout=15)
    assert incomplete.returncode and "requires oauth.enabled" in incomplete.stderr
    rendered = _run(render + [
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
        assert f"key: EUREKA_{kind.upper()}_PILOT_ACTOR" not in workload


def test_failed_release_preview_prevents_upgrade(tmp_path):
    helm = tmp_path / "helm"
    calls = tmp_path / "calls"
    helm.write_text('#!/bin/sh\necho "$@" >> "$CALLS"\nexit 1\n', newline="\n")
    helm.chmod(0o755)
    result = _run([ROOT / "scripts/deploy.sh"], env={
        **os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CALLS": str(calls.as_posix()),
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
    default_render = _run(render, text=True, check=True, capture_output=True, timeout=15)
    assert "EUREKA_DWS_MCP" not in default_render.stdout
    incomplete = _run(render + ["--set", "dwsMcp.enabled=true"],
                                text=True, capture_output=True, timeout=15)
    assert incomplete.returncode and "dwsMcp.enabled requires oauth.enabled" in incomplete.stderr
    rendered = _run(render + [
        "--set", "runtime.bot=true,runtime.worker=true,oauth.enabled=true,oauth.calendarRead=true,dwsMcp.enabled=true",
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
    assert "key: EUREKA_DWS_MCP_ACTOR" not in worker
    assert "EUREKA_CALENDAR_READ_ENABLED" in worker and "EUREKA_CALENDAR_READ_ACTOR" not in rendered
    assert "key: EUREKA_DWS_MCP_TODO_URL" in worker



def test_api_cold_start_is_separate_from_liveness_and_readiness():
    rendered = _run([
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--show-only", "templates/api.yaml",
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    startup, runtime = rendered.split("startupProbe:", 1)[1].split("livenessProbe:", 1)
    assert "/health/live" in startup and "periodSeconds: 5" in startup and "failureThreshold: 24" in startup
    assert "/health/live" in runtime and "readinessProbe:" in runtime and "/health/ready" in runtime


@pytest.mark.parametrize("ask, group, callback", [
    (True, False, True), (True, True, True), (False, False, True), (True, False, False),
])
def test_private_card_callbacks_get_question_key_independently_of_group_interaction(ask, group, callback):
    rendered = _run([
        "helm", "template", "fixture", str(ROOT / "deploy/helm/eureka"),
        "--set", "runtime.bot=true,runtime.worker=true,oauth.enabled=true,oauth.selfProfile=true",
        "--set", f"model.askEnabled={str(ask).lower()},groupInteraction.enabled={str(group).lower()},confirmationCard.enabled={str(callback).lower()}",
        "--set-string", "image.repository=registry.invalid/eureka,image.digest=sha256:" + "a" * 64,
        "--set-string", "installationSecretName=fixture-install,oauth.secretName=fixture-oauth,model.questionSecretName=fixture-question,model.providerSecretName=fixture-provider",
    ], text=True, check=True, capture_output=True, timeout=15).stdout
    docs = rendered.split("\n---\n")
    api = next(doc for doc in docs if "kind: Deployment" in doc and "name: fixture-api\n" in doc)
    assert ("name: EUREKA_MODEL_QUESTION_KEY" in api) is (ask and callback)
    assert ("name: EUREKA_GROUP_INTERACTION_ENABLED" in api) is (group and callback)
    assert ("name: \"fixture-question\"" in api) is (ask and callback)
    assert "fixture-provider" not in api
