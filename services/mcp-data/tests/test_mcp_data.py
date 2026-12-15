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


class FakeDataBackend:
    def read_crm(self, account_id=None, region=None, segment=None, limit=20):
        return [{"account_id": account_id or "C-1001", "name": "ACME", "credit_vnd": 500_000_000}]

    def read_erp(self, account_id=None, kind="orders", status=None, limit=20):
        return [{"order_id": "O-1", "account_id": account_id or "C-1001", "amount_vnd": 10_000_000}]

    def query_gold(self, view="account_facts", account_id=None):
        return {"gold_version": 3, "view": view, "data": [{"account_id": account_id or "C-1001", "confirmed_total_vnd": 200_000_000}]}

    def get_lineage(self, limit=10):
        return {"gold_version": 3, "events": [{"step": "publish", "gold_version": 3}]}


def test_mcp_data_tools_list_and_rbac():
    app = create_app(jwt_secret=SECRET, backend=FakeDataBackend())
    tc = TestClient(app)

    assert tc.get("/health").status_code == 200

    # Missing token -> 401
    assert tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401

    v_hdr = {"Authorization": f"Bearer {_tok('viewer')}"}
    a_hdr = {"Authorization": f"Bearer {_tok('analyst')}"}

    # tools/list
    lst = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=v_hdr)
    assert lst.status_code == 200
    names = {t["name"] for t in lst.json()["result"]["tools"]}
    assert {"describe_dataset", "read_crm", "read_erp", "query_gold", "get_lineage"}.issubset(names)

    # viewer can read_crm & query_gold, denied read_erp (403)
    assert tc.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_crm", "arguments": {"account_id": "C-1001"}}}, headers=v_hdr).status_code == 200
    assert tc.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "read_erp", "arguments": {}}}, headers=v_hdr).status_code == 403

    # analyst can read_erp
    erp = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_erp", "arguments": {"account_id": "C-1001"}}}, headers=a_hdr)
    assert erp.status_code == 200
    assert tc.get("/metrics").status_code == 200
