from __future__ import annotations

import hmac
import os
import time
import uuid
from typing import Any, Optional

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from app.agent import LangGraphAgentEngine
from app.auth import TOOL_PERMISSIONS, can_use_tool, issue_token, verify_token
from app.gateway import HttpToolGateway
from app.metrics import AGENT_CHAT_SECONDS, AGENT_CHATS_TOTAL, AGENT_TOOL_DENIED_TOTAL


class LoginRequest(BaseModel):
    username: str
    password: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    thread_id: Optional[str] = None


class ResumeRequest(BaseModel):
    thread_id: str = Field(..., min_length=1)
    approve: bool


class ToolCallRequest(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


def create_app(
    jwt_secret: Optional[str] = None,
    analyst_password: Optional[str] = None,
    viewer_password: Optional[str] = None,
    tool_gateway: Any = None,
    agent_engine: Any = None,
) -> FastAPI:
    secret = jwt_secret if jwt_secret is not None else os.environ.get("JWT_SECRET", "")
    users = {
        "analyst": (
            analyst_password if analyst_password is not None else os.environ.get("ANALYST_PASSWORD", ""),
            "analyst",
        ),
        "viewer": (
            viewer_password if viewer_password is not None else os.environ.get("VIEWER_PASSWORD", ""),
            "viewer",
        ),
    }
    gateway = tool_gateway if tool_gateway is not None else HttpToolGateway()
    engine = agent_engine if agent_engine is not None else LangGraphAgentEngine(tool_gateway=gateway)

    app = FastAPI(title="agent-api", version="1.0.0")

    def get_current_user(authorization: Optional[str] = Header(default=None)) -> tuple[dict[str, Any], str]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        raw_token = authorization[len("Bearer ") :]
        try:
            claims = verify_token(raw_token, secret=secret)
        except jwt.PyJWTError:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        return claims, raw_token

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/auth/login")
    def login(req: LoginRequest) -> dict[str, str]:
        entry = users.get(req.username)
        if not entry:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        expected_pw, role = entry
        if not expected_pw or not hmac.compare_digest(req.password, expected_pw):
            raise HTTPException(status_code=401, detail="Invalid credentials")
        token = issue_token(sub=req.username, role=role, secret=secret)
        return {"access_token": token, "token_type": "bearer", "role": role}

    @app.post("/chat")
    def chat(
        req: ChatRequest,
        auth: tuple[dict[str, Any], str] = Depends(get_current_user),
    ) -> dict[str, Any]:
        claims, raw_token = auth
        thread_id = req.thread_id or str(uuid.uuid4())
        thread_key = f"{claims['sub']}:{thread_id}"
        t0 = time.monotonic()
        try:
            res = engine.invoke(req.message, thread_key, claims, raw_token)
            outcome = res.get("status", "done")
            AGENT_CHATS_TOTAL.labels(outcome=outcome).inc()
            AGENT_CHAT_SECONDS.observe(time.monotonic() - t0)
            return {
                "thread_id": thread_id,
                "status": res["status"],
                "answer": res.get("answer", ""),
                "tool_calls": res.get("tool_calls", []),
                "denied_tools": res.get("denied_tools", []),
                "interrupt": res.get("interrupt"),
            }
        except Exception as exc:
            AGENT_CHATS_TOTAL.labels(outcome="error").inc()
            AGENT_CHAT_SECONDS.observe(time.monotonic() - t0)
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/chat/resume")
    def chat_resume(
        req: ResumeRequest,
        auth: tuple[dict[str, Any], str] = Depends(get_current_user),
    ) -> dict[str, Any]:
        claims, raw_token = auth
        if claims.get("role") not in ("analyst", "admin"):
            raise HTTPException(status_code=403, detail="Only analyst or admin can approve requests")
        thread_key = f"{claims['sub']}:{req.thread_id}"
        t0 = time.monotonic()
        try:
            res = engine.resume(thread_key, req.approve, claims, raw_token)
            AGENT_CHATS_TOTAL.labels(outcome=res.get("status", "done")).inc()
            AGENT_CHAT_SECONDS.observe(time.monotonic() - t0)
            return {
                "thread_id": req.thread_id,
                "status": res["status"],
                "answer": res.get("answer", ""),
                "tool_calls": res.get("tool_calls", []),
                "denied_tools": res.get("denied_tools", []),
                "interrupt": res.get("interrupt"),
            }
        except Exception as exc:
            AGENT_CHATS_TOTAL.labels(outcome="error").inc()
            AGENT_CHAT_SECONDS.observe(time.monotonic() - t0)
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/threads/{thread_id}")
    def get_thread(
        thread_id: str,
        auth: tuple[dict[str, Any], str] = Depends(get_current_user),
    ) -> dict[str, Any]:
        claims, _ = auth
        thread_key = f"{claims['sub']}:{thread_id}"
        info = engine.get_thread(thread_key)
        if info is None:
            raise HTTPException(status_code=404, detail="Thread not found")
        return {
            "thread_id": thread_id,
            "messages": info["messages"],
            "checkpoint_id": info["checkpoint_id"],
            "last": info["last"],
        }

    @app.post("/tools/call")
    def call_tool(
        req: ToolCallRequest,
        auth: tuple[dict[str, Any], str] = Depends(get_current_user),
    ) -> dict[str, Any]:
        claims, raw_token = auth
        if req.tool not in TOOL_PERMISSIONS:
            raise HTTPException(status_code=404, detail=f"Unknown tool: {req.tool}")
        role = claims["role"]
        if not can_use_tool(role, req.tool):
            AGENT_TOOL_DENIED_TOTAL.labels(tool=req.tool, role=role).inc()
            raise HTTPException(status_code=403, detail=f"Role '{role}' is not allowed to call '{req.tool}'")
        result = gateway.call_tool(req.tool, req.args, raw_token)
        return {"tool": req.tool, "result": result}

    @app.get("/sandbox/probe")
    def sandbox_probe(
        auth: tuple[dict[str, Any], str] = Depends(get_current_user),
    ) -> dict[str, str]:
        return gateway.probe_sandbox()

    return app


app = create_app()
