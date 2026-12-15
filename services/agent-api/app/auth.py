from __future__ import annotations

import time
from typing import Any

import jwt

JWT_ISSUER = "vin-day28"
JWT_ALGORITHM = "HS256"

TOOL_PERMISSIONS: dict[str, set[str]] = {
    "describe_dataset": {"viewer", "analyst", "admin", "research"},
    "read_crm": {"viewer", "analyst", "admin"},
    "read_erp": {"analyst", "admin"},
    "query_gold": {"viewer", "analyst", "admin"},
    "get_lineage": {"viewer", "analyst", "admin"},
    "search_documents": {"viewer", "analyst", "admin", "research"},
    "get_document": {"viewer", "analyst", "admin", "research"},
    "create_credit_request": {"analyst", "admin"},
    "run_python": {"viewer", "analyst", "admin"},
    "ask_research_agent": {"analyst", "admin"},
}


def can_use_tool(role: str, tool_name: str) -> bool:
    allowed = TOOL_PERMISSIONS.get(tool_name)
    if allowed is None:
        return False
    return role in allowed


def issue_token(sub: str, role: str, secret: str, ttl_seconds: int = 3600) -> str:
    now = int(time.time())
    payload = {
        "iss": JWT_ISSUER,
        "sub": sub,
        "role": role,
        "iat": now,
        "exp": now + ttl_seconds,
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def verify_token(token: str, secret: str) -> dict[str, Any]:
    claims = jwt.decode(
        token,
        secret,
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={"require": ["sub", "role", "exp"]},
    )
    return claims
