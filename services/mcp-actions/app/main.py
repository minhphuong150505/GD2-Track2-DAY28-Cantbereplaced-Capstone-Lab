from __future__ import annotations

import hashlib
import os
from typing import Any, Optional

import jwt
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import BaseModel

MCP_CALLS_TOTAL = Counter("day28_mcp_actions_calls_total", "Total MCP actions calls", ["tool", "outcome"])

TOOLS_SPEC = [
    {
        "name": "create_credit_request",
        "description": "Tạo yêu cầu nâng hạn mức tín dụng trong ERP (idempotent, chỉ analyst/admin).",
    }
]


class RpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: Any = None
    method: str
    params: dict[str, Any] = {}


def derive_request_id(idempotency_key: str) -> str:
    num = int(hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:8], 16) % 900000 + 100000
    return f"R-{num}"


class PostgresActionsRepo:
    def __init__(self) -> None:
        self.db_url = os.environ.get("DATABASE_URL", "")

    def account_exists(self, account_id: str) -> bool:
        with psycopg.connect(self.db_url) as conn:
            row = conn.execute("SELECT 1 FROM crm.accounts WHERE account_id = %s", (account_id,)).fetchone()
            return row is not None

    def get_request(self, request_id: str):
        with psycopg.connect(self.db_url) as conn:
            row = conn.execute(
                "SELECT request_id, status FROM erp.credit_requests WHERE request_id = %s",
                (request_id,),
            ).fetchone()
            return {"request_id": row[0], "status": row[1]} if row else None

    def insert_request(self, request_id: str, account_id: str, requested_vnd: int, reason: str, idempotency_key: str):
        with psycopg.connect(self.db_url, autocommit=True) as conn:
            conn.execute(
                """
                INSERT INTO erp.credit_requests (request_id, account_id, requested_vnd, reason, status, idempotency_key)
                VALUES (%s, %s, %s, %s, 'submitted', %s)
                ON CONFLICT (request_id) DO NOTHING
                """,
                (request_id, account_id, int(requested_vnd), reason, idempotency_key),
            )


def create_app(jwt_secret: Optional[str] = None, repo: Any = None) -> FastAPI:
    secret = jwt_secret if jwt_secret is not None else os.environ.get("JWT_SECRET", "")
    r = repo if repo is not None else PostgresActionsRepo()
    app = FastAPI(title="mcp-actions", version="1.0.0")

    def verify_jwt(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        token = authorization[len("Bearer ") :]
        try:
            claims = jwt.decode(token, secret, algorithms=["HS256"], issuer="vin-day28", options={"require": ["sub", "role", "exp"]})
        except jwt.PyJWTError:
            raise HTTPException(status_code=401, detail="Invalid token")
        return claims

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/metrics")
    def metrics():
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/mcp")
    def mcp_rpc(req: RpcRequest, claims: dict[str, Any] = Depends(verify_jwt)):
        if req.method == "tools/list":
            return {"jsonrpc": "2.0", "id": req.id, "result": {"tools": TOOLS_SPEC}}

        if req.method == "tools/call":
            name = req.params.get("name", "")
            if name != "create_credit_request":
                raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
            if claims.get("role") not in {"analyst", "admin"}:
                MCP_CALLS_TOTAL.labels(tool=name, outcome="denied").inc()
                raise HTTPException(status_code=403, detail="Only analyst/admin can create credit requests")

            args = req.params.get("arguments") or {}
            account_id = str(args.get("account_id", "")).strip()
            requested_vnd = int(args.get("requested_vnd", 0))
            reason = str(args.get("reason", "")).strip()
            idem_key = str(args.get("idempotency_key", "")).strip()

            if not (0 < requested_vnd <= 5_000_000_000):
                raise HTTPException(status_code=422, detail="requested_vnd out of range")
            if not (8 <= len(idem_key) <= 80):
                raise HTTPException(status_code=422, detail="idempotency_key must be 8..80 chars")
            if not r.account_exists(account_id):
                raise HTTPException(status_code=404, detail=f"Account {account_id} not found")

            req_id = derive_request_id(idem_key)
            existing = r.get_request(req_id)
            if existing is not None:
                MCP_CALLS_TOTAL.labels(tool=name, outcome="replay").inc()
                return {
                    "jsonrpc": "2.0",
                    "id": req.id,
                    "result": {
                        "request_id": req_id,
                        "status": existing.get("status", "submitted"),
                        "created": False,
                        "idempotent_replay": True,
                    },
                }

            r.insert_request(req_id, account_id, requested_vnd, reason, idem_key)
            MCP_CALLS_TOTAL.labels(tool=name, outcome="created").inc()
            return {
                "jsonrpc": "2.0",
                "id": req.id,
                "result": {
                    "request_id": req_id,
                    "status": "submitted",
                    "created": True,
                    "idempotent_replay": False,
                },
            }

        raise HTTPException(status_code=400, detail=f"Unsupported method: {req.method}")

    return app


app = create_app()
