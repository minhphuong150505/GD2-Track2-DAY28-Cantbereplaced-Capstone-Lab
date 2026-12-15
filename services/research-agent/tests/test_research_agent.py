import sys
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from app.main import create_app  # noqa: E402

SECRET = "unit-test-secret-0123456789abcdef"
A2A = "a2a-token-for-tests"
HITS = [{"doc_id": "DOC-CREDIT-02", "title": "Trần hạn mức theo phân khúc", "snippet": "sme 400 triệu, mid 2 tỷ, enterprise 10 tỷ"},
        {"doc_id": "DOC-CREDIT-01", "title": "Điều kiện", "snippet": "5 đơn paid"}]


def make(search=None, llm=None):
    seen = {}

    async def default_search(q, token):
        seen["token"] = token
        return HITS

    async def default_llm(q, hits):
        return "Trần sme là 400 triệu VND [DOC-CREDIT-02]."

    app = create_app(a2a_token=A2A, jwt_secret=SECRET, search_fn=search or default_search, llm_fn=llm or default_llm)
    return TestClient(app), seen


def send(client, text="Trần hạn mức?", token=A2A, **cfg):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    body = {"jsonrpc": "2.0", "id": 1, "method": "message/send",
            "params": {"message": {"role": "user", "parts": [{"kind": "text", "text": text}]}, "configuration": cfg}}
    return client.post("/", json=body, headers=h)


def test_agent_card_public():
    c, _ = make()
    r = c.get("/.well-known/agent-card.json")
    assert r.status_code == 200
    card = r.json()
    assert card["name"] == "research-agent" and card["skills"][0]["id"] == "policy-research" and card["url"]
    assert c.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("tok", [None, "wrong", ""])
def test_post_requires_token(tok):
    c, _ = make()
    assert send(c, token=tok).status_code == 401


def test_completed_task_with_answer_and_sources():
    c, seen = make()
    res = send(c).json()["result"]
    assert res["status"]["state"] == "completed"
    names = {a["name"]: a for a in res["artifacts"]}
    assert "400 triệu" in names["answer"]["parts"][0]["text"]
    assert names["sources"]["parts"][0]["data"]["doc_ids"] == ["DOC-CREDIT-02"]
    assert res["metadata"]["state_history"][0] == "working" and res["metadata"]["state_history"][-1] == "completed"
    claims = jwt.decode(seen["token"], SECRET, algorithms=["HS256"], issuer="vin-day28")
    assert claims["role"] == "research" and claims["exp"] - claims["iat"] <= 120


def test_failure_becomes_failed_not_hang():
    async def boom(q, t):
        raise RuntimeError("qdrant chết")

    c, _ = make(search=boom)
    res = send(c).json()["result"]
    assert res["status"]["state"] == "failed"
    assert "qdrant chết" in res["status"]["message"]["parts"][0]["text"]


def test_llm_failure_failed():
    async def bad_llm(q, h):
        raise TimeoutError("hết giờ")

    c, _ = make(llm=bad_llm)
    assert send(c).json()["result"]["status"]["state"] == "failed"


def test_no_hits_still_completes():
    async def none(q, t):
        return []

    c, _ = make(search=none)
    res = send(c).json()["result"]
    assert res["status"]["state"] == "completed"


def test_tasks_get_and_errors():
    c, _ = make()
    tid = send(c).json()["result"]["id"]
    got = c.post("/", json={"jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": tid}}, headers={"Authorization": f"Bearer {A2A}"})
    assert got.json()["result"]["status"]["state"] == "completed"
    miss = c.post("/", json={"jsonrpc": "2.0", "id": 3, "method": "tasks/get", "params": {"id": "nope"}}, headers={"Authorization": f"Bearer {A2A}"})
    assert miss.json()["error"]["code"] == -32001
    bad = c.post("/", json={"jsonrpc": "2.0", "id": 4, "method": "zzz"}, headers={"Authorization": f"Bearer {A2A}"})
    assert bad.json()["error"]["code"] == -32601
    empty = send(c, text="  ")
    assert empty.json()["error"]["code"] == -32602


def test_metrics_exposed():
    c, _ = make()
    send(c)
    assert "day28_a2a_tasks_total" in c.get("/metrics").text
