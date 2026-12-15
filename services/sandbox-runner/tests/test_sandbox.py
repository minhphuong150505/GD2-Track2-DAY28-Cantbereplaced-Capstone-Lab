import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from app.main import create_app  # noqa: E402
from app.runner import DockerSandboxRunner, SandboxConfig  # noqa: E402


class FakeContainer:
    def __init__(
        self,
        exit_code=0,
        stdout=b"42\n",
        stderr=b"",
        oom_killed=False,
        runtime="runc",
        timeout=False,
    ):
        self._exit_code = exit_code
        self._stdout = stdout
        self._stderr = stderr
        self._timeout = timeout
        self.attrs = {
            "State": {"OOMKilled": oom_killed},
            "HostConfig": {"Runtime": runtime},
        }
        self.started = False
        self.killed = False
        self.removed = False

    def start(self):
        self.started = True

    def wait(self, timeout=None):
        if self._timeout:
            raise TimeoutError("timed out")
        return {"StatusCode": self._exit_code}

    def kill(self):
        self.killed = True

    def reload(self):
        pass

    def logs(self, stdout=True, stderr=False):
        if stdout and not stderr:
            return self._stdout
        if stderr and not stdout:
            return self._stderr
        return self._stdout + self._stderr

    def remove(self, force=True):
        self.removed = True


def _make_fake_docker(container: FakeContainer, runtimes=None):
    client = MagicMock()
    client.info.return_value = {"Runtimes": runtimes or {"runc": {}}}
    client.containers.create.return_value = container
    return client


def test_runner_enforces_hardening_and_removes_container():
    c = FakeContainer(exit_code=0, stdout=b"hello\n", runtime="runc")
    client = _make_fake_docker(c)
    runner = DockerSandboxRunner(client=client, config=SandboxConfig())

    res = runner.run("print('hello')")

    assert res.exit_code == 0
    assert res.timed_out is False
    assert res.stdout == "hello\n"
    assert res.stderr == ""
    assert res.oom_killed is False
    assert res.runtime == "runc"
    assert c.started is True
    assert c.removed is True

    kwargs = client.containers.create.call_args.kwargs
    assert kwargs["network_mode"] == "none"
    assert kwargs["read_only"] is True
    assert kwargs["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in kwargs["security_opt"]
    assert kwargs["user"] == "65534"
    assert kwargs["command"] == ["python", "-I", "-c", "print('hello')"]
    assert "/tmp" in kwargs["tmpfs"]
    assert "noexec" in kwargs["tmpfs"]["/tmp"]


def test_runner_prefers_runsc_when_available():
    c = FakeContainer(exit_code=0, stdout=b"ok\n", runtime="runsc")
    client = _make_fake_docker(c, runtimes={"runc": {}, "runsc": {}})
    runner = DockerSandboxRunner(client=client, config=SandboxConfig())

    assert runner.detect_runtime() == "runsc"
    res = runner.run("print('ok')")
    assert res.runtime == "runsc"
    assert client.containers.create.call_args.kwargs["runtime"] == "runsc"


def test_runner_handles_timeout_and_truncates_output():
    c = FakeContainer(stdout=b"a" * 5000, stderr=b"e" * 3000, timeout=True)
    client = _make_fake_docker(c)
    runner = DockerSandboxRunner(client=client, config=SandboxConfig(timeout_seconds=1))

    res = runner.run("while True: pass")

    assert res.timed_out is True
    assert res.exit_code == 137
    assert c.killed is True
    assert c.removed is True
    assert len(res.stdout) == 4000
    assert len(res.stderr) == 2000


def test_api_auth_validation_and_metrics():
    c = FakeContainer(exit_code=0, stdout=b"15\n")
    client = _make_fake_docker(c)
    runner = DockerSandboxRunner(client=client, config=SandboxConfig())
    app = create_app(token="secret-sandbox-token", runner=runner)
    tc = TestClient(app)

    assert tc.get("/health").status_code == 200

    # Missing or wrong token -> 401
    assert tc.post("/run", json={"code": "print(1)"}).status_code == 401
    assert tc.post("/run", json={"code": "print(1)"}, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert tc.get("/probe").status_code == 401

    headers = {"Authorization": "Bearer secret-sandbox-token"}

    # Empty or oversized code -> 422
    assert tc.post("/run", json={"code": ""}, headers=headers).status_code == 422
    assert tc.post("/run", json={"code": "x" * 8001}, headers=headers).status_code == 422

    # Valid run
    resp = tc.post("/run", json={"code": "print(sum(range(6)))"}, headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["exit_code"] == 0
    assert body["stdout"] == "15\n"
    assert body["runtime"] == "runc"

    # Probe
    probe = tc.get("/probe", headers=headers)
    assert probe.status_code == 200
    assert "kernel" in probe.json()
    assert probe.json()["runtime"] == "runc"

    # Metrics
    metrics = tc.get("/metrics")
    assert metrics.status_code == 200
    assert "day28_sandbox_runs_total" in metrics.text
