from __future__ import annotations

import os
from typing import Any, Optional

import httpx
import jwt
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from psycopg.rows import dict_row
from pydantic import BaseModel

MCP_CALLS_TOTAL = Counter("day28_mcp_data_calls_total", "Total MCP data tool calls", ["tool", "outcome"])

TOOL_ROLES: dict[str, set[str]] = {
    "describe_dataset": {"viewer", "analyst", "admin", "research"},
    "read_crm": {"viewer", "analyst", "admin"},
    "read_erp": {"analyst", "admin"},
    "query_gold": {"viewer", "analyst", "admin"},
    "get_lineage": {"viewer", "analyst", "admin"},
}

TOOLS_SPEC = [
    {"name": "describe_dataset", "description": "Mô tả schema các tập dữ liệu CRM, ERP, Gold."},
    {"name": "read_crm", "description": "Đọc thông tin khách hàng CRM (account_id, region, segment, limit)."},
    {"name": "read_erp", "description": "Đọc đơn hàng (kind=orders) hoặc yêu cầu hạn mức (kind=credit_requests) trong ERP (chỉ analyst/admin)."},
    {"name": "query_gold", "description": "Truy vấn Gold lakehouse (view=account_facts|region_summary, account_id?) kèm gold_version."},
    {"name": "get_lineage", "description": "Lấy lịch sử lineage và gold_version mới nhất."},
]


class RpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: Any = None
    method: str
    params: dict[str, Any] = {}


class PostgresPipelineBackend:
    def __init__(self) -> None:
        self.db_url = os.environ.get("DATABASE_URL", "")
        self.pipeline_url = os.environ.get("PIPELINE_URL", "http://pipeline:8000").rstrip("/")
        self.pipeline_token = os.environ.get("PIPELINE_TOKEN", "")

    def read_crm(self, account_id=None, region=None, segment=None, limit=20):
        clauses, vals = [], []
        if account_id:
            clauses.append("account_id = %s")
            vals.append(account_id)
        if region:
            clauses.append("region = %s")
            vals.append(region)
        if segment:
            clauses.append("segment = %s")
            vals.append(segment)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM crm.accounts {where} ORDER BY account_id LIMIT %s"
        vals.append(min(int(limit or 20), 200))
        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            return conn.execute(sql, vals).fetchall()

    def read_erp(self, account_id=None, kind="orders", status=None, limit=20):
        table = "erp.credit_requests" if kind == "credit_requests" else "erp.orders"
        clauses, vals = [], []
        if account_id:
            clauses.append("account_id = %s")
            vals.append(account_id)
        if status:
            clauses.append("status = %s")
            vals.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM {table} {where} LIMIT %s"
        vals.append(min(int(limit or 20), 200))
        with psycopg.connect(self.db_url, row_factory=dict_row) as conn:
            return conn.execute(sql, vals).fetchall()

    def query_gold(self, view="account_facts", account_id=None):
        hdrs = {"Authorization": f"Bearer {self.pipeline_token}"}
        with httpx.Client(timeout=15.0) as client:
            if view == "region_summary":
                r = client.get(f"{self.pipeline_url}/gold/region_summary", headers=hdrs)
            elif account_id:
                r = client.get(f"{self.pipeline_url}/facts/{account_id}", headers=hdrs)
            else:
                r = client.get(f"{self.pipeline_url}/publication", headers=hdrs)
            r.raise_for_status()
            return r.json()

    def get_lineage(self, limit=10):
        hdrs = {"Authorization": f"Bearer {self.pipeline_token}"}
        with httpx.Client(timeout=15.0) as client:
            r = client.get(f"{self.pipeline_url}/lineage/events", params={"limit": int(limit or 10)}, headers=hdrs)
            r.raise_for_status()
            return r.json()


def create_app(jwt_secret: Optional[str] = None, backend: Any = None) -> FastAPI:
    secret = jwt_secret if jwt_secret is not None else os.environ.get("JWT_SECRET", "")
    be = backend if backend is not None else PostgresPipelineBackend()
    app = FastAPI(title="mcp-data", version="1.0.0")

    def verify_jwt(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        token = authorization[len("Bearer ") :]
        try:
            claims = jwt.decode(token, secret, algorithms=["HS256"], issuer="vin-day28", options={"require": ["sub", "role", "exp"]})
        except jwt.PyJWTError:
            raise HTTPException(status_code=401, detail="Invalid token")
        if claims.get("role") not in {"viewer", "analyst", "admin", "research"}:
            raise HTTPException(status_code=403, detail="Unknown role")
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
            args = req.params.get("arguments") or {}
            allowed = TOOL_ROLES.get(name)
            if allowed is None:
                raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
            if claims["role"] not in allowed:
                MCP_CALLS_TOTAL.labels(tool=name, outcome="denied").inc()
                raise HTTPException(status_code=403, detail=f"Role '{claims['role']}' denied for '{name}'")

            if name == "describe_dataset":
                res = {"datasets": ["crm.accounts", "erp.orders", "erp.credit_requests", "gold.account_facts", "gold.region_summary"]}
            elif name == "read_crm":
                res = be.read_crm(**args)
            elif name == "read_erp":
                res = be.read_erp(**args)
            elif name == "query_gold":
                res = be.query_gold(**args)
            elif name == "get_lineage":
                res = be.get_lineage(**args)
            else:
                raise HTTPException(status_code=404, detail="Unknown tool")

            MCP_CALLS_TOTAL.labels(tool=name, outcome="ok").inc()
            return {"jsonrpc": "2.0", "id": req.id, "result": res}

        raise HTTPException(status_code=400, detail=f"Unsupported method: {req.method}")

    return app


app = create_app()
