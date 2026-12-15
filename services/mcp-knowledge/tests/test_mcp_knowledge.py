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


class FakeResp:
    def __init__(self, data):
        self._d = data
        self.status_code = 200

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


class FakeClient:
    sent = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        FakeClient.sent.append((url, json))
        if url.endswith("/points/search"):
            return FakeResp({"result": [{"score": 0.91, "payload": {"doc_id": "DOC-CREDIT-02", "title": "Trần", "category": "credit",
                                                                      "min_role": "viewer", "content": "sme 400 triệu"}}]})
        return FakeResp({"result": {"points": [{"payload": {"doc_id": "DOC-CREDIT-02", "title": "Trần", "category": "credit",
                                                            "min_role": "viewer", "content": "sme 400 triệu"}}]}})


def call(client, role, name, args):
    return client.post("/mcp", headers={**HDR, "Authorization": f"Bearer {issue_token('u', role, SECRET)}"},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})


@pytest.fixture(scope="module")
def shared():
    with TestClient(main.app) as c:
        yield c


@pytest.fixture()
def client(shared, monkeypatch):
    async def fake_embed(text):
        return [0.0] * 384

    FakeClient.sent = []
    monkeypatch.setattr(main, "embed_query", fake_embed)
    monkeypatch.setattr(main.httpx, "AsyncClient", FakeClient)
    return shared


def test_visible_min_roles():
    assert main.visible_min_roles("viewer") == ["viewer"]
    assert main.visible_min_roles("research") == ["viewer"]
    assert main.visible_min_roles("analyst") == ["viewer", "analyst"]
    assert main.visible_min_roles("admin") == ["viewer", "analyst", "admin"]
    assert main.visible_min_roles("???") == []


def test_filter_pushed_into_qdrant_query(client):
    r = call(client, "viewer", "search_documents", {"query": "trần hạn mức", "top_k": 3, "category": "credit"})
    assert r.status_code == 200
    url, body = FakeClient.sent[-1]
    assert url.endswith("/collections/docs/points/search")
    must = body["filter"]["must"]
    assert {"key": "min_role", "match": {"any": ["viewer"]}} in must
    assert {"key": "category", "match": {"value": "credit"}} in must
    assert body["limit"] == 3
    hit = r.json()["result"]["structuredContent"]["results"][0]
    assert hit["doc_id"] == "DOC-CREDIT-02"


def test_research_role_allowed_and_analyst_wider(client):
    assert call(client, "research", "search_documents", {"query": "chính sách"}).status_code == 200
    call(client, "analyst", "search_documents", {"query": "chính sách"})
    assert FakeClient.sent[-1][1]["filter"]["must"][0]["match"]["any"] == ["viewer", "analyst"]


def test_get_document_filtered_by_role(client):
    r = call(client, "viewer", "get_document", {"doc_id": "DOC-CREDIT-02"})
    assert r.json()["result"]["structuredContent"]["content"] == "sme 400 triệu"
    url, body = FakeClient.sent[-1]
    assert {"key": "min_role", "match": {"any": ["viewer"]}} in body["filter"]["must"]


@pytest.mark.parametrize("args", [{"query": "x"}, {"query": "chính sách", "top_k": 0}, {"query": "chính sách", "top_k": 11},
                                  {"query": "chính sách", "category": "zzz"}])
def test_search_validation(client, args):
    assert call(client, "viewer", "search_documents", args).json()["result"]["isError"] is True


def test_get_document_rejects_bad_id(client):
    assert call(client, "viewer", "get_document", {"doc_id": "x' or 1=1"}).json()["result"]["isError"] is True


def test_no_token_401(client):
    assert client.post("/mcp", headers=HDR, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
