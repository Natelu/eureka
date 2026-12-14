import json
import os
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest


@pytest.fixture(scope="module")
def api_url():
    # Pass the bound socket to the child so parallel runs cannot steal the port.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        fd = listener.fileno()
        args = [sys.executable, "-m", "uvicorn", "eureka.apps.api:app", "--app-dir", "src", "--no-access-log"]
        if os.name == "nt":
            listener.close()
            proc = subprocess.Popen([*args, "--host", "127.0.0.1", "--port", str(port)])
        else:
            proc = subprocess.Popen([*args, "--fd", str(fd)], pass_fds=(fd,))
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and proc.poll() is None:
                try:
                    with urlopen(base + "/health/live", timeout=0.5):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                pytest.fail("API process did not start")
            yield base
        finally:
            proc.terminate()
            proc.wait(timeout=10)


@pytest.mark.parametrize("route", ["live", "ready"])
def test_probes(api_url, route):
    with urlopen(f"{api_url}/health/{route}", timeout=2) as response:
        assert json.load(response) == {"status": route}


def test_only_health_routes_available(api_url):
    with pytest.raises(HTTPError) as error:
        urlopen(api_url + "/internal/tasks", timeout=2)
    assert error.value.code == 404
