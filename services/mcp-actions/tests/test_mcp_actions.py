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


class FakeActionsRepo:
    def __init__(self):
        self.accounts = {"C-1001"}
        self.requests = {}

    def account_exists(self, account_id: str) -> bool:
        return account_id in self.accounts

    def get_request(self, request_id: str):
        return self.requests.get(request_id)

    def insert_request(self, request_id: str, account_id: str, requested_vnd: int, reason: str, idempotency_key: str):
        self.requests[request_id] = {
            "request_id": request_id,
            "account_id": account_id,
            "requested_vnd": requested_vnd,
            "reason": reason,
            "status": "submitted",
        }


def test_mcp_actions_rbac_and_idempotency():
    repo = FakeActionsRepo()
    app = create_app(jwt_secret=SECRET, repo=repo)
    tc = TestClient(app)

    assert tc.get("/health").status_code == 200
    v_hdr = {"Authorization": f"Bearer {_tok('viewer')}"}
    a_hdr = {"Authorization": f"Bearer {_tok('analyst')}"}

    args = {
        "account_id": "C-1001",
        "requested_vnd": 600_000_000,
        "reason": "Tăng đơn hàng",
        "idempotency_key": "idem-key-12345678",
    }

    # viewer -> 403
    assert tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_credit_request", "arguments": args}}, headers=v_hdr).status_code == 403

    # analyst 1st call -> created=True
    r1 = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "create_credit_request", "arguments": args}}, headers=a_hdr)
    assert r1.status_code == 200
    d1 = r1.json()["result"]
    assert d1["created"] is True
    assert d1["idempotent_replay"] is False
    assert d1["request_id"].startswith("R-")

    # analyst 2nd call same key -> same request_id, idempotent_replay=True
    r2 = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "create_credit_request", "arguments": args}}, headers=a_hdr)
    assert r2.status_code == 200
    d2 = r2.json()["result"]
    assert d2["request_id"] == d1["request_id"]
    assert d2["created"] is False
    assert d2["idempotent_replay"] is True
    assert len(repo.requests) == 1
