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
        rendered = subprocess.run([ROOT / "scripts" / f"{script}.sh"], env=env, text=True, check=True,
                                  capture_output=True, timeout=15).stdout
        for name in names:
            assert f"- name: {name}\n" in rendered
        assert rendered.count("imagePullSecrets:") == (len(names) if mode == "registry" else 0)
        assert rendered.count('name: "fixture-read-only-registry"') == (len(names) if mode == "registry" else 0)
        assert rendered.count('kubernetes.io/hostname: "fixture-local-node"') == (
            len(names) if mode == "preloaded" else 0
        )
        assert rendered.count("imagePullPolicy: Never") == (len(names) if mode == "preloaded" else 0)
        assert rendered.count(f'image: "{env["IMAGE_REPOSITORY"]}@{env["IMAGE_DIGEST"]}"') == len(names)
