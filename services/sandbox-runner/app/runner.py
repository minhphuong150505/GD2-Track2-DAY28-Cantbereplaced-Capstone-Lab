from __future__ import annotations

import platform
import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SandboxConfig:
    image: str = "python:3.12-slim"
    timeout_seconds: int = 10
    mem_limit: str = "128m"
    pids_limit: int = 64
    nano_cpus: int = 500_000_000
    stdout_limit: int = 4000
    stderr_limit: int = 2000


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    oom_killed: bool
    runtime: str
    seconds: float


class DockerSandboxRunner:
    def __init__(self, client: Any = None, config: SandboxConfig | None = None) -> None:
        self._client = client
        self.config = config or SandboxConfig()

    def _get_client(self) -> Any:
        if self._client is None:
            import docker

            self._client = docker.from_env()
        return self._client

    def detect_runtime(self) -> str:
        try:
            info = self._get_client().info()
            runtimes = info.get("Runtimes") or {}
            if "runsc" in runtimes:
                return "runsc"
        except Exception:
            pass
        return "runc"

    def probe(self) -> dict[str, str]:
        return {
            "kernel": platform.release(),
            "runtime": self.detect_runtime(),
        }

    def run(self, code: str) -> SandboxResult:
        client = self._get_client()
        runtime = self.detect_runtime()
        start = time.monotonic()
        container = None
        timed_out = False
        exit_code = 1
        oom_killed = False
        actual_runtime = runtime
        stdout_text = ""
        stderr_text = ""

        try:
            container = client.containers.create(
                image=self.config.image,
                command=["python", "-I", "-c", code],
                network_mode="none",
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                user="65534",
                pids_limit=self.config.pids_limit,
                mem_limit=self.config.mem_limit,
                memswap_limit=self.config.mem_limit,
                nano_cpus=self.config.nano_cpus,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=32m"},
                runtime=runtime,
                detach=True,
            )
            container.start()
            try:
                wait_res = container.wait(timeout=self.config.timeout_seconds)
                exit_code = int(wait_res.get("StatusCode", 1))
            except Exception:
                timed_out = True
                exit_code = 137
                try:
                    container.kill()
                except Exception:
                    pass

            try:
                container.reload()
                attrs = getattr(container, "attrs", {}) or {}
                oom_killed = bool((attrs.get("State") or {}).get("OOMKilled", False))
                actual_runtime = (attrs.get("HostConfig") or {}).get("Runtime") or runtime
            except Exception:
                pass

            try:
                raw_out = container.logs(stdout=True, stderr=False) or b""
                raw_err = container.logs(stdout=False, stderr=True) or b""
                stdout_text = raw_out.decode("utf-8", errors="replace")[: self.config.stdout_limit]
                stderr_text = raw_err.decode("utf-8", errors="replace")[: self.config.stderr_limit]
            except Exception:
                pass
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    pass

        elapsed = round(time.monotonic() - start, 4)
        return SandboxResult(
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout_text,
            stderr=stderr_text,
            oom_killed=oom_killed,
            runtime=actual_runtime,
            seconds=elapsed,
        )
