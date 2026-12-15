from __future__ import annotations

import os
import uuid
from typing import Any

import httpx

MCP_TOOL_ROUTING: dict[str, str] = {
    "describe_dataset": "mcp_data",
    "read_crm": "mcp_data",
    "read_erp": "mcp_data",
    "query_gold": "mcp_data",
    "get_lineage": "mcp_data",
    "search_documents": "mcp_knowledge",
    "get_document": "mcp_knowledge",
    "create_credit_request": "mcp_actions",
}


class HttpToolGateway:
    def __init__(self) -> None:
        self.mcp_urls = {
            "mcp_data": os.environ.get("MCP_DATA_URL", "http://mcp-data:8000/mcp"),
            "mcp_knowledge": os.environ.get("MCP_KNOWLEDGE_URL", "http://mcp-knowledge:8000/mcp"),
            "mcp_actions": os.environ.get("MCP_ACTIONS_URL", "http://mcp-actions:8000/mcp"),
        }
        self.sandbox_url = os.environ.get("SANDBOX_URL", "http://sandbox-runner:8000")
        self.sandbox_token = os.environ.get("SANDBOX_TOKEN", "")
        self.research_url = os.environ.get("RESEARCH_AGENT_URL", "http://research-agent:8000")
        self.a2a_token = os.environ.get("A2A_TOKEN", "")

    def probe_sandbox(self) -> dict[str, str]:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(
                f"{self.sandbox_url}/probe",
                headers={"Authorization": f"Bearer {self.sandbox_token}"},
            )
            resp.raise_for_status()
            return resp.json()

    def call_tool(self, tool: str, args: dict[str, Any], user_token: str) -> Any:
        if tool == "run_python":
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"{self.sandbox_url}/run",
                    json={"code": args.get("code", "")},
                    headers={"Authorization": f"Bearer {self.sandbox_token}"},
                )
                resp.raise_for_status()
                return resp.json()

        if tool == "ask_research_agent":
            payload = {
                "jsonrpc": "2.0",
                "id": str(uuid.uuid4()),
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "parts": [{"kind": "text", "text": args.get("question", "")}],
                    }
                },
            }
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(
                    f"{self.research_url}/",
                    json=payload,
                    headers={"Authorization": f"Bearer {self.a2a_token}"},
                )
                resp.raise_for_status()
                return resp.json()

        server_key = MCP_TOOL_ROUTING.get(tool)
        if not server_key:
            raise KeyError(f"Unknown tool: {tool}")

        url = self.mcp_urls[server_key]
        rpc_body = {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(
                url,
                json=rpc_body,
                headers={
                    "Authorization": f"Bearer {user_token}",
                    "Accept": "application/json, text/event-stream",
                },
            )
            resp.raise_for_status()
            return resp.json()
