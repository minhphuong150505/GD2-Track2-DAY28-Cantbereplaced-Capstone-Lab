from __future__ import annotations

import os
from typing import Any, Optional

import httpx
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import BaseModel

MCP_CALLS_TOTAL = Counter("day28_mcp_knowledge_calls_total", "Total MCP knowledge calls", ["tool", "outcome"])

ALLOWED_ROLES_FOR_MIN: dict[str, list[str]] = {
    "viewer": ["viewer"],
    "research": ["viewer", "analyst"],
    "analyst": ["viewer", "analyst"],
    "admin": ["viewer", "analyst", "admin"],
}

TOOLS_SPEC = [
    {"name": "search_documents", "description": "Tìm kiếm ngữ nghĩa tài liệu chính sách nội bộ (lọc min_role ngay trong Qdrant)."},
    {"name": "get_document", "description": "Đọc toàn văn tài liệu chính sách theo doc_id."},
]


class RpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: Any = None
    method: str
    params: dict[str, Any] = {}


class QdrantKnowledgeBackend:
    def __init__(self) -> None:
        self.qdrant_url = os.environ.get("QDRANT_URL", "http://qdrant:6333").rstrip("/")
        self.qdrant_key = os.environ.get("QDRANT_API_KEY", "")
        self.litellm_url = os.environ.get("LITELLM_URL", "http://litellm:4000").rstrip("/")
        self.litellm_key = os.environ.get("LITELLM_API_KEY", "")

    def _embed(self, text: str) -> list[float]:
        with httpx.Client(timeout=30.0) as client:
            r = client.post(
                f"{self.litellm_url}/v1/embeddings",
                json={"model": "embed", "input": text},
                headers={"Authorization": f"Bearer {self.litellm_key}"},
            )
            r.raise_for_status()
            return r.json()["data"][0]["embedding"]

    def search_documents(self, query: str, role: str, top_k: int = 4, category: Optional[str] = None):
        vec = self._embed(query)
        must = [{"key": "min_role", "match": {"any": ALLOWED_ROLES_FOR_MIN.get(role, ["viewer"])}}]
        if category:
            must.append({"key": "category", "match": {"value": category}})
        with httpx.Client(timeout=15.0) as client:
            r = client.post(
                f"{self.qdrant_url}/collections/docs/points/search",
                json={"vector": vec, "limit": min(int(top_k or 4), 20), "with_payload": True, "filter": {"must": must}},
                headers={"api-key": self.qdrant_key},
            )
            r.raise_for_status()
            return [{"score": p["score"], **(p.get("payload") or {})} for p in r.json().get("result", [])]

    def get_document(self, doc_id: str, role: str):
        must = [
            {"key": "doc_id", "match": {"value": doc_id}},
            {"key": "min_role", "match": {"any": ALLOWED_ROLES_FOR_MIN.get(role, ["viewer"])}},
        ]
        with httpx.Client(timeout=15.0) as client:
            r = client.post(
                f"{self.qdrant_url}/collections/docs/points/scroll",
                json={"limit": 1, "with_payload": True, "filter": {"must": must}},
                headers={"api-key": self.qdrant_key},
            )
            r.raise_for_status()
            pts = (r.json().get("result") or {}).get("points") or []
            return pts[0].get("payload") if pts else None


def create_app(jwt_secret: Optional[str] = None, backend: Any = None) -> FastAPI:
    secret = jwt_secret if jwt_secret is not None else os.environ.get("JWT_SECRET", "")
    be = backend if backend is not None else QdrantKnowledgeBackend()
    app = FastAPI(title="mcp-knowledge", version="1.0.0")

    def verify_jwt(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        token = authorization[len("Bearer ") :]
        try:
            claims = jwt.decode(token, secret, algorithms=["HS256"], issuer="vin-day28", options={"require": ["sub", "role", "exp"]})
        except jwt.PyJWTError:
            raise HTTPException(status_code=401, detail="Invalid token")
        if claims.get("role") not in ALLOWED_ROLES_FOR_MIN:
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
            if name == "search_documents":
                res = be.search_documents(
                    query=args.get("query", ""),
                    role=claims["role"],
                    top_k=args.get("top_k", 4),
                    category=args.get("category"),
                )
            elif name == "get_document":
                res = be.get_document(doc_id=args.get("doc_id", ""), role=claims["role"])
            else:
                raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
            MCP_CALLS_TOTAL.labels(tool=name, outcome="ok").inc()
            return {"jsonrpc": "2.0", "id": req.id, "result": res}
        raise HTTPException(status_code=400, detail=f"Unsupported method: {req.method}")

    return app


app = create_app()
