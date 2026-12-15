import sys
import time
from pathlib import Path

import jwt
from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from app.main import create_app  # noqa: E402

SECRET = "test-jwt-secret-32-chars-minimum!!"


def _tok(role: str) -> str:
    now = int(time.time())
    return jwt.encode({"iss": "vin-day28", "sub": role, "role": role, "iat": now, "exp": now + 60}, SECRET, algorithm="HS256")


class FakeKnowledgeBackend:
    def __init__(self):
        self.last_role = None

    def search_documents(self, query: str, role: str, top_k: int = 4, category=None):
        self.last_role = role
        docs = [{"doc_id": "DOC-CREDIT-05", "title": "Chính sách tín dụng", "min_role": "viewer", "score": 0.9}]
        if role in ("analyst", "admin", "research"):
            docs.append({"doc_id": "DOC-CREDIT-06", "title": "Nội bộ analyst", "min_role": "analyst", "score": 0.85})
        return docs[:top_k]

    def get_document(self, doc_id: str, role: str):
        if doc_id == "DOC-CREDIT-06" and role == "viewer":
            return None
        return {"doc_id": doc_id, "content": "Nội dung tài liệu"}


def test_mcp_knowledge_role_filtering():
    backend = FakeKnowledgeBackend()
    app = create_app(jwt_secret=SECRET, backend=backend)
    tc = TestClient(app)

    assert tc.get("/health").status_code == 200
    v_hdr = {"Authorization": f"Bearer {_tok('viewer')}"}
    a_hdr = {"Authorization": f"Bearer {_tok('analyst')}"}

    r_v = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_documents", "arguments": {"query": "hạn mức"}}}, headers=v_hdr)
    assert r_v.status_code == 200
    assert backend.last_role == "viewer"
    assert len(r_v.json()["result"]) == 1

    r_a = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_documents", "arguments": {"query": "hạn mức"}}}, headers=a_hdr)
    assert r_a.status_code == 200
    assert len(r_a.json()["result"]) == 2
