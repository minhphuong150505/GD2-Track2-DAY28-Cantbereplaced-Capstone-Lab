from __future__ import annotations

import hmac
import os
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import BaseModel, Field

from app.runner import DockerSandboxRunner, SandboxConfig

SANDBOX_RUNS_TOTAL = Counter(
    "day28_sandbox_runs_total",
    "Total sandbox Python executions by outcome",
    ["outcome"],
)


class RunRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=8000)


class RunResponse(BaseModel):
    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    oom_killed: bool
    runtime: str
    seconds: float


def create_app(
    token: Optional[str] = None,
    runner: Optional[DockerSandboxRunner] = None,
) -> FastAPI:
    expected_token = token if token is not None else os.environ.get("SANDBOX_TOKEN", "")
    if runner is None:
        cfg = SandboxConfig(
            image=os.environ.get("SANDBOX_IMAGE", "python:3.12-slim"),
            timeout_seconds=int(os.environ.get("SANDBOX_TIMEOUT_SECONDS", "10")),
            mem_limit=os.environ.get("SANDBOX_MEM_LIMIT", "128m"),
            pids_limit=int(os.environ.get("SANDBOX_PIDS_LIMIT", "64")),
        )
        runner = DockerSandboxRunner(config=cfg)

    app = FastAPI(title="sandbox-runner", version="1.0.0")

    def verify_token(authorization: Optional[str] = Header(default=None)) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        provided = authorization[len("Bearer ") :]
        if not expected_token or not hmac.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="Invalid bearer token")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/probe", dependencies=[Depends(verify_token)])
    def probe() -> dict[str, str]:
        return runner.probe()

    @app.post("/run", response_model=RunResponse, dependencies=[Depends(verify_token)])
    def run_code(req: RunRequest) -> RunResponse:
        res = runner.run(req.code)
        if res.timed_out:
            outcome = "timeout"
        elif res.exit_code == 0:
            outcome = "ok"
        else:
            outcome = "error"
        SANDBOX_RUNS_TOTAL.labels(outcome=outcome).inc()
        return RunResponse(
            exit_code=res.exit_code,
            timed_out=res.timed_out,
            stdout=res.stdout,
            stderr=res.stderr,
            oom_killed=res.oom_killed,
            runtime=res.runtime,
            seconds=res.seconds,
        )

    return app


app = create_app()
