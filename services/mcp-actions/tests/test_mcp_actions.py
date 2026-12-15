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


def call(client, token, args):
    return client.post("/mcp", headers={**HDR, "Authorization": f"Bearer {token}"},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "create_credit_request", "arguments": args}})


@pytest.fixture(scope="module")
def shared():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def client(shared, monkeypatch):
    db = {}

    def fake_create(account_id, vnd, reason, key):
        if account_id == "C-9999":
            raise main.ToolError(f"Tài khoản {account_id} không tồn tại.")
        rid = main.request_id_for(key)
        if key in db:
            return {"request_id": db[key], "status": "submitted", "created": False, "idempotent_replay": True}
        db[key] = rid
        return {"request_id": rid, "status": "submitted", "created": True, "idempotent_replay": False}

    monkeypatch.setattr(main, "_create", fake_create)
    shared.db = db
    return shared


def good(**kw):
    a = {"account_id": "C-1001", "requested_vnd": 50_000_000, "reason": "Mở rộng", "idempotency_key": "abcdefgh-1234"}
    a.update(kw)
    return a


def test_request_id_derived_from_key():
    assert main.request_id_for("abcdefgh-1234") == main.request_id_for("abcdefgh-1234")
    assert main.request_id_for("abcdefgh-1234") != main.request_id_for("abcdefgh-1235")
    assert main.request_id_for("k" * 8).startswith("R-")


def test_viewer_denied_403_and_no_write(client):
    r = call(client, issue_token("v", "viewer", SECRET), good())
    assert r.status_code == 403
    assert client.db == {}


def test_missing_token_401(client):
    r = client.post("/mcp", headers=HDR, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


def test_idempotent_twice_same_key_one_row(client):
    t = issue_token("a", "analyst", SECRET)
    r1 = call(client, t, good()).json()["result"]["structuredContent"]
    r2 = call(client, t, good()).json()["result"]["structuredContent"]
    assert r1["created"] is True and r2["created"] is False and r2["idempotent_replay"] is True
    assert r1["request_id"] == r2["request_id"]
    assert len(client.db) == 1


@pytest.mark.parametrize("bad", [
    {"requested_vnd": 0}, {"requested_vnd": -5}, {"requested_vnd": 5_000_000_001},
    {"idempotency_key": "short"}, {"idempotency_key": "x" * 81},
    {"account_id": "X-1"}, {"reason": "   "},
])
def test_validation_rejects(client, bad):
    r = call(client, issue_token("a", "analyst", SECRET), good(**bad))
    assert r.status_code == 200
    assert r.json()["result"]["isError"] is True
    assert client.db == {}


def test_unknown_account_error(client):
    r = call(client, issue_token("a", "analyst", SECRET), good(account_id="C-9999"))
    assert r.json()["result"]["isError"] is True


def test_boundary_max_ok(client):
    r = call(client, issue_token("a", "admin", SECRET), good(requested_vnd=5_000_000_000))
    assert r.json()["result"]["structuredContent"]["created"] is True
