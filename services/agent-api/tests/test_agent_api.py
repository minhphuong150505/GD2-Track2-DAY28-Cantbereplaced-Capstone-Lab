import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from app.auth import can_use_tool, issue_token, verify_token  # noqa: E402
from app.hitl import compute_idempotency_key, validate_credit_request_args  # noqa: E402
from app.main import create_app  # noqa: E402


class FakeToolGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], str]] = []

    def call_tool(self, tool: str, args: dict[str, Any], user_token: str) -> Any:
        self.calls.append((tool, args, user_token))
        if tool == "read_crm":
            return {"account_id": args.get("account_id", "C-1001"), "credit_vnd": 500_000_000}
        if tool == "create_credit_request":
            return {
                "request_id": "R-12345",
                "status": "submitted",
                "created": True,
                "idempotent_replay": False,
            }
        return {"ok": True}

    def probe_sandbox(self) -> dict[str, str]:
        return {"kernel": "6.8.0-test", "runtime": "runc"}


class FakeAgentEngine:
    def __init__(self) -> None:
        self.threads: dict[str, list[dict[str, str]]] = {}
        self.pending_interrupts: dict[str, dict[str, Any]] = {}

    def invoke(self, message: str, thread_key: str, claims: dict[str, Any], user_token: str) -> dict[str, Any]:
        msgs = self.threads.setdefault(thread_key, [])
        msgs.append({"role": "user", "content": message})

        if "nâng hạn mức" in message.lower() and claims["role"] in ("analyst", "admin"):
            interrupt_payload = {
                "action": "create_credit_request",
                "account_id": "C-1001",
                "requested_vnd": 600_000_000,
                "reason": "Tăng đơn hàng Q4",
                "message": "Cần duyệt yêu cầu nâng hạn mức cho C-1001",
            }
            self.pending_interrupts[thread_key] = interrupt_payload
            return {
                "status": "approval_required",
                "answer": "",
                "tool_calls": [],
                "denied_tools": [],
                "interrupt": interrupt_payload,
            }

        if claims["role"] == "viewer" and "đơn hàng erp" in message.lower():
            answer = "Vai trò viewer không có quyền đọc ERP."
            msgs.append({"role": "assistant", "content": answer})
            return {
                "status": "done",
                "answer": answer,
                "tool_calls": [],
                "denied_tools": ["read_erp"],
                "interrupt": None,
            }

        answer = f"Đã xử lý: {message}"
        msgs.append({"role": "assistant", "content": answer})
        return {
            "status": "done",
            "answer": answer,
            "tool_calls": ["read_crm"],
            "denied_tools": [],
            "interrupt": None,
        }

    def resume(self, thread_key: str, approve: bool, claims: dict[str, Any], user_token: str) -> dict[str, Any]:
        self.pending_interrupts.pop(thread_key, None)
        msgs = self.threads.setdefault(thread_key, [])
        if approve:
            answer = "Đã tạo yêu cầu R-12345 (submitted)."
            msgs.append({"role": "assistant", "content": answer})
            return {
                "status": "done",
                "answer": answer,
                "tool_calls": ["create_credit_request"],
                "denied_tools": [],
                "interrupt": None,
            }
        answer = "Người duyệt đã từ chối yêu cầu."
        msgs.append({"role": "assistant", "content": answer})
        return {
            "status": "done",
            "answer": answer,
            "tool_calls": [],
            "denied_tools": [],
            "interrupt": None,
        }

    def get_thread(self, thread_key: str) -> dict[str, Any] | None:
        if thread_key not in self.threads:
            return None
        msgs = self.threads[thread_key]
        return {
            "messages": len(msgs),
            "checkpoint_id": f"ckpt-{len(msgs)}",
            "last": msgs[-4:],
        }


def test_jwt_and_rbac_matrix():
    secret = "test-jwt-secret-32-chars-minimum!!"
    tok = issue_token(sub="analyst", role="analyst", secret=secret, ttl_seconds=60)
    claims = verify_token(tok, secret=secret)
    assert claims["sub"] == "analyst"
    assert claims["role"] == "analyst"
    assert claims["iss"] == "vin-day28"

    # Viewer restrictions
    assert can_use_tool("viewer", "read_crm") is True
    assert can_use_tool("viewer", "query_gold") is True
    assert can_use_tool("viewer", "run_python") is True
    assert can_use_tool("viewer", "read_erp") is False
    assert can_use_tool("viewer", "create_credit_request") is False
    assert can_use_tool("viewer", "ask_research_agent") is False

    # Analyst permissions
    assert can_use_tool("analyst", "read_erp") is True
    assert can_use_tool("analyst", "create_credit_request") is True
    assert can_use_tool("analyst", "ask_research_agent") is True

    # Research permissions
    assert can_use_tool("research", "search_documents") is True
    assert can_use_tool("research", "read_crm") is False


def test_hitl_validation_and_idempotency_key():
    assert validate_credit_request_args("C-1001", 100_000_000, "Tăng đơn") is None
    assert validate_credit_request_args("N/A", 100_000_000, "Lý do") is not None
    assert validate_credit_request_args("C-1001", 0, "Lý do") is not None
    assert validate_credit_request_args("C-1001", 6_000_000_000, "Lý do") is not None
    assert validate_credit_request_args("C-1001", 100_000, "   ") is not None

    k1 = compute_idempotency_key("analyst:t1", "C-1001", 500_000_000, "Tăng đơn")
    k2 = compute_idempotency_key("analyst:t1", "C-1001", 500_000_000, " Tăng đơn ")
    k3 = compute_idempotency_key("analyst:t1", "C-1001", 600_000_000, "Tăng đơn")
    assert k1 == k2
    assert k1 != k3
    assert 8 <= len(k1) <= 80


def test_agent_api_endpoints_auth_rbac_hitl_and_threads():
    gateway = FakeToolGateway()
    engine = FakeAgentEngine()
    app = create_app(
        jwt_secret="test-jwt-secret-32-chars-minimum!!",
        analyst_password="analyst-pass",
        viewer_password="viewer-pass",
        tool_gateway=gateway,
        agent_engine=engine,
    )
    tc = TestClient(app)

    assert tc.get("/health").status_code == 200

    # Login wrong password -> 401
    assert tc.post("/auth/login", json={"username": "analyst", "password": "wrong"}).status_code == 401

    # Login analyst & viewer
    a_tok = tc.post("/auth/login", json={"username": "analyst", "password": "analyst-pass"}).json()["access_token"]
    v_tok = tc.post("/auth/login", json={"username": "viewer", "password": "viewer-pass"}).json()["access_token"]
    a_hdr = {"Authorization": f"Bearer {a_tok}"}
    v_hdr = {"Authorization": f"Bearer {v_tok}"}

    # /tools/call RBAC & 404
    assert tc.post("/tools/call", json={"tool": "read_crm", "args": {"account_id": "C-1001"}}, headers=v_hdr).status_code == 200
    assert tc.post("/tools/call", json={"tool": "read_erp", "args": {}}, headers=v_hdr).status_code == 403
    assert tc.post("/tools/call", json={"tool": "unknown_tool", "args": {}}, headers=a_hdr).status_code == 404

    # /chat & HITL /chat/resume
    chat_res = tc.post(
        "/chat",
        json={"message": "Tạo yêu cầu nâng hạn mức cho C-1001", "thread_id": "th-1"},
        headers=a_hdr,
    )
    assert chat_res.status_code == 200
    assert chat_res.json()["status"] == "approval_required"
    assert chat_res.json()["interrupt"]["account_id"] == "C-1001"

    # Viewer cannot resume -> 403
    assert tc.post("/chat/resume", json={"thread_id": "th-1", "approve": True}, headers=v_hdr).status_code == 403

    # Analyst resumes -> done
    res_ok = tc.post("/chat/resume", json={"thread_id": "th-1", "approve": True}, headers=a_hdr)
    assert res_ok.status_code == 200
    assert res_ok.json()["status"] == "done"
    assert "create_credit_request" in res_ok.json()["tool_calls"]

    # Thread isolation: analyst can read th-1, viewer gets 404
    assert tc.get("/threads/th-1", headers=a_hdr).status_code == 200
    assert tc.get("/threads/th-1", headers=v_hdr).status_code == 404

    # Sandbox probe & metrics
    probe = tc.get("/sandbox/probe", headers=a_hdr)
    assert probe.status_code == 200
    assert probe.json()["runtime"] == "runc"

    metrics = tc.get("/metrics")
    assert metrics.status_code == 200
    assert "day28_agent_chats_total" in metrics.text
    assert "day28_agent_chat_seconds" in metrics.text
