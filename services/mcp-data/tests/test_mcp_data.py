import os
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

SECRET = "unit-test-secret-0123456789abcdef"
os.environ["JWT_SECRET"] = SECRET

from app import main  # noqa: E402
from app.security import issue_token  # noqa: E402

HDR = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client, token, method, params=None, rid=1):
    h = dict(HDR)
    if token:
        h["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


def call(client, token, name, args):
    return rpc(client, token, "tools/call", {"name": name, "arguments": args})


@pytest.fixture(scope="module")
def shared():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def client(shared, monkeypatch):
    rows = {"crm": [{"id": "C-1001", "display_name": "Công ty A", "region": "Hà Nội", "segment": "sme",
                     "status": "active", "credit_vnd": 100_000_000, "updated_at": "2026-01-01T00:00:00+00:00"}]}

    def fake_query(sql, params):
        fake_query.last = (sql, params)
        return rows["crm"] if "crm.accounts" in sql else [{"id": "O-1", "account_id": "C-1001", "amount_vnd": 5, "status": "paid", "updated_at": "x"}]

    async def fake_pipeline(path):
        if path.startswith("/facts/"):
            return {"account_id": path.split("/")[-1], "confirmed_total_vnd": 7, "gold_version": 42}
        if path == "/publication":
            return {"gold_version": 42, "published_at": "t"}
        if path.startswith("/lineage/events"):
            return [{"eventType": "COMPLETE"}]
        return {}

    monkeypatch.setattr(main, "_query", fake_query)
    monkeypatch.setattr(main, "_pipeline_get", fake_pipeline)
    shared.fake_query = fake_query
    return shared


def tok(role):
    return issue_token("tester", role, SECRET)


def test_health_and_metrics_public(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert "day28_mcp_tool_calls_total" in client.get("/metrics").text or client.get("/metrics").status_code == 200


def test_no_token_or_bad_token_401(client):
    assert rpc(client, None, "tools/list").status_code == 401
    assert rpc(client, "abc.def.ghi", "tools/list").status_code == 401
    assert rpc(client, issue_token("x", "root", SECRET), "tools/list").status_code == 401  # role lạ
    assert rpc(client, issue_token("x", "viewer", "wrong-secret-wrong-secret-xx"), "tools/list").status_code == 401


def test_tools_list_has_five_tools(client):
    r = rpc(client, tok("viewer"), "tools/list")
    assert r.status_code == 200
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert names == {"describe_dataset", "read_crm", "read_erp", "query_gold", "get_lineage"}


def test_viewer_denied_read_erp_at_http(client):
    r = call(client, tok("viewer"), "read_erp", {"kind": "orders"})
    assert r.status_code == 403
    assert "read_erp" in r.text
    assert not hasattr(client.fake_query, "last") or "erp.orders" not in client.fake_query.last[0]


def test_viewer_reads_crm_and_params_bound(client):
    r = call(client, tok("viewer"), "read_crm", {"account_id": "C-1001"})
    assert r.status_code == 200
    res = r.json()["result"]
    assert not res.get("isError")
    assert "C-1001" in res["content"][0]["text"]
    sql, params = client.fake_query.last
    assert "%s" in sql and "C-1001" not in sql and params[0] == "C-1001"


def test_sql_injection_rejected(client):
    r = call(client, tok("analyst"), "read_crm", {"account_id": "C-1001' OR '1'='1"})
    assert r.json()["result"]["isError"] is True


def test_analyst_read_erp_ok_and_validation(client):
    ok = call(client, tok("analyst"), "read_erp", {"account_id": "C-1001", "kind": "orders", "status": "paid"})
    assert not ok.json()["result"].get("isError")
    bad = call(client, tok("analyst"), "read_erp", {"kind": "orders", "status": "submitted"})
    assert bad.json()["result"]["isError"] is True
    bad2 = call(client, tok("analyst"), "read_erp", {"kind": "orders", "limit": 0})
    assert bad2.json()["result"]["isError"] is True


def test_query_gold_has_version(client):
    r = call(client, tok("viewer"), "query_gold", {"view": "account_facts", "account_id": "C-1001"})
    assert r.json()["result"]["structuredContent"]["gold_version"] == 42
    missing = call(client, tok("viewer"), "query_gold", {"view": "account_facts"})
    assert missing.json()["result"]["isError"] is True


def test_get_lineage_has_version(client):
    r = call(client, tok("analyst"), "get_lineage", {"limit": 3})
    assert r.json()["result"]["structuredContent"]["gold_version"] == 42


def test_pipeline_timeout_becomes_clear_tool_error(client, monkeypatch):
    import httpx

    class Slow:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, *a, **k): raise httpx.ReadTimeout("")

    monkeypatch.undo()  # dùng _pipeline_get thật
    monkeypatch.setattr(main.httpx, "AsyncClient", Slow)
    r = call(client, tok("viewer"), "query_gold", {"view": "account_facts", "account_id": "C-1001"})
    res = r.json()["result"]
    assert res["isError"] is True
    assert "không phản hồi kịp" in res["content"][0]["text"]
