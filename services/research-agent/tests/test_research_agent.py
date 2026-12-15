import sys
from pathlib import Path

from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from app.main import create_app  # noqa: E402


class FakeResearchExecutor:
    def execute(self, question: str):
        return {
            "answer": "Trần hạn mức theo phân khúc được quy định trong [DOC-CREDIT-05].",
            "sources": ["DOC-CREDIT-05"],
        }


def test_research_agent_card_public_and_rpc_auth():
    app = create_app(a2a_token="secret-a2a-token", executor=FakeResearchExecutor())
    tc = TestClient(app)

    assert tc.get("/health").status_code == 200
    card = tc.get("/.well-known/agent-card.json")
    assert card.status_code == 200
    assert card.json()["name"] == "research-agent"

    payload = {
        "jsonrpc": "2.0",
        "id": "req-1",
        "method": "message/send",
        "params": {"message": {"role": "user", "parts": [{"kind": "text", "text": "Trần hạn mức theo phân khúc?"}]}},
    }

    # Missing token -> 401
    assert tc.post("/", json=payload).status_code == 401

    # Valid token -> completed with artifacts
    res = tc.post("/", json=payload, headers={"Authorization": "Bearer secret-a2a-token"})
    assert res.status_code == 200
    body = res.json()["result"]
    assert body["status"]["state"] == "completed"
    artifact_names = {a["name"] for a in body["artifacts"]}
    assert {"answer", "sources"}.issubset(artifact_names)
    assert "day28_a2a_tasks_total" in tc.get("/metrics").text
