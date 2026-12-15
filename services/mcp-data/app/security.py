"""Lớp bảo mật dùng chung cho 3 MCP server (mcp-data, mcp-knowledge, mcp-actions).

NGUỒN CHÂN LÝ của file này nằm ở `services/_shared/security.py`. Mỗi service build với context riêng
nên có một bản sao tại `services/<service>/app/security.py` (đồng bộ bằng `make sync-shared`;
`make check` fail nếu các bản sao lệch nhau).

Thiết kế "không tin lẫn nhau": mỗi MCP server tự verify JWT của người gọi (HS256, iss, exp/sub/role bắt buộc),
tự áp ma trận quyền công cụ, đếm metric. Có hai lớp chặn:
  1. Middleware ASGI: từ chối 401 (token xấu) hoặc 403 (vai trò không được gọi công cụ) NGAY ở HTTP, trước khi vào MCP.
  2. Decorator `guarded`: kiểm tra lại trong chính hàm công cụ (phòng thủ chiều sâu, và dùng được khi gọi trực tiếp trong test).
"""
from __future__ import annotations

import contextvars
import functools
import hmac
import json
import os
import time
from typing import Any, Awaitable, Callable

import jwt
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

JWT_ISSUER = "vin-day28"
JWT_ALGORITHM = "HS256"
KNOWN_ROLES = {"viewer", "analyst", "admin", "research"}
# thứ bậc để so sánh min_role của tài liệu (research được coi ngang viewer: đặc quyền tối thiểu)
ROLE_RANK = {"viewer": 0, "research": 0, "analyst": 1, "admin": 2}

# Ma trận quyền công cụ, khớp docs/API-SPEC.md. Mỗi MCP server chỉ dùng phần của mình.
TOOL_ROLES: dict[str, set[str]] = {
    "describe_dataset": {"viewer", "analyst", "admin", "research"},
    "read_crm": {"viewer", "analyst", "admin"},
    "read_erp": {"analyst", "admin"},
    "query_gold": {"viewer", "analyst", "admin"},
    "get_lineage": {"viewer", "analyst", "admin"},
    "search_documents": {"viewer", "analyst", "admin", "research"},
    "get_document": {"viewer", "analyst", "admin", "research"},
    "create_credit_request": {"analyst", "admin"},
}

TOOL_CALLS = Counter("day28_mcp_tool_calls_total", "Số lần gọi công cụ MCP", ["server", "tool", "outcome"])
TOOL_DENIED = Counter("day28_mcp_tool_denied_total", "Số lần công cụ MCP bị từ chối quyền", ["server", "tool", "role"])
TOOL_SECONDS = Histogram("day28_mcp_tool_seconds", "Thời gian xử lý công cụ MCP", ["server", "tool"])

CURRENT_CLAIMS: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("current_claims", default=None)


class Forbidden(Exception):
    """Vai trò không được phép dùng công cụ."""


class ToolError(Exception):
    """Lỗi nghiệp vụ/tham số, thông điệp trả thẳng cho mô hình."""


def verify_token(token: str, secret: str) -> dict[str, Any]:
    """Giải mã JWT: chỉ HS256 (không nhận "none"), đúng issuer, bắt buộc exp/sub/role, role thuộc tập biết trước."""
    if not secret:
        raise jwt.InvalidTokenError("JWT_SECRET chưa cấu hình")
    claims = jwt.decode(
        token,
        secret,
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={"require": ["exp", "sub", "role"]},
    )
    if claims.get("role") not in KNOWN_ROLES:
        raise jwt.InvalidTokenError("role không hợp lệ")
    return claims


def issue_token(sub: str, role: str, secret: str, ttl_seconds: int = 120) -> str:
    now = int(time.time())
    return jwt.encode(
        {"iss": JWT_ISSUER, "sub": sub, "role": role, "iat": now, "exp": now + ttl_seconds},
        secret,
        algorithm=JWT_ALGORITHM,
    )


def allowed_roles(tool: str) -> set[str]:
    return TOOL_ROLES.get(tool, set())


def bearer_from_headers(headers: list[tuple[bytes, bytes]]) -> str | None:
    """Lấy JWT từ `Authorization: Bearer`, hoặc `x-mcp-<server>-authorization` (LiteLLM /mcp chuyển tiếp header này)."""
    found: dict[str, str] = {}
    for k, v in headers:
        name = k.decode("latin-1").lower()
        if name == "authorization" or (name.startswith("x-mcp-") and name.endswith("-authorization")):
            found[name] = v.decode("latin-1")
    for name in ("authorization", *sorted(found)):
        val = found.get(name)
        if val and val.lower().startswith("bearer "):
            return val[7:].strip()
    return None


def guarded(server: str, tool: str) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Decorator cho công cụ async: kiểm tra vai trò (từ contextvar do middleware đặt), đếm metric, đo thời gian."""

    def deco(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            claims = CURRENT_CLAIMS.get()
            role = (claims or {}).get("role", "anonymous")
            if claims is None or role not in allowed_roles(tool):
                TOOL_DENIED.labels(server, tool, role).inc()
                TOOL_CALLS.labels(server, tool, "denied").inc()
                raise Forbidden(f"Vai trò '{role}' không được phép dùng công cụ '{tool}'.")
            t0 = time.monotonic()
            try:
                out = await fn(*args, **kwargs)
                TOOL_CALLS.labels(server, tool, "ok").inc()
                return out
            except ToolError:
                TOOL_CALLS.labels(server, tool, "invalid").inc()
                raise
            except Exception:
                TOOL_CALLS.labels(server, tool, "error").inc()
                raise
            finally:
                TOOL_SECONDS.labels(server, tool).observe(time.monotonic() - t0)

        return wrapper

    return deco


class JWTGuardMiddleware:
    """ASGI middleware: /health và /metrics công khai; mọi đường khác cần JWT hợp lệ.

    Với POST tới endpoint MCP, đọc thân JSON-RPC: nếu `tools/call` gọi công cụ mà vai trò không được phép -> HTTP 403
    (đếm `day28_mcp_tool_denied_total`). Thân được phát lại nguyên vẹn cho MCP.
    """

    PUBLIC = {"/health", "/metrics"}

    def __init__(self, app: Callable[..., Awaitable[None]], server: str, secret: str | None = None) -> None:
        self.app = app
        self.server = server
        self.secret = secret if secret is not None else os.environ.get("JWT_SECRET", "")

    async def _reply(self, send: Callable[..., Awaitable[None]], status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Awaitable[Any]], send: Callable[..., Awaitable[None]]) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path in self.PUBLIC:
            await self.app(scope, receive, send)
            return

        token = bearer_from_headers(scope.get("headers", []))
        if not token:
            await self._reply(send, 401, {"error": "thiếu bearer token"})
            return
        try:
            claims = verify_token(token, self.secret)
        except jwt.PyJWTError as exc:
            await self._reply(send, 401, {"error": f"token không hợp lệ: {type(exc).__name__}"})
            return

        if scope.get("method") == "POST":
            body = b""
            more = True
            while more:
                msg = await receive()
                body += msg.get("body", b"")
                more = msg.get("more_body", False)
            denied = self._denied_tool(body, claims["role"])
            if denied:
                TOOL_DENIED.labels(self.server, denied, claims["role"]).inc()
                TOOL_CALLS.labels(self.server, denied, "denied").inc()
                await self._reply(send, 403, {
                    "jsonrpc": "2.0", "id": None,
                    "error": {"code": -32001, "message": f"Vai trò '{claims['role']}' không được phép dùng công cụ '{denied}'."},
                })
                return
            sent = False

            async def replay() -> dict[str, Any]:
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            receive_fn: Callable[..., Awaitable[Any]] = replay
        else:
            receive_fn = receive

        tok = CURRENT_CLAIMS.set(claims)
        try:
            await self.app(scope, receive_fn, send)
        finally:
            CURRENT_CLAIMS.reset(tok)

    @staticmethod
    def _denied_tool(body: bytes, role: str) -> str | None:
        try:
            payload = json.loads(body or b"null")
        except ValueError:
            return None
        msgs = payload if isinstance(payload, list) else [payload]
        for m in msgs:
            if isinstance(m, dict) and m.get("method") == "tools/call":
                name = (m.get("params") or {}).get("name")
                if name in TOOL_ROLES and role not in TOOL_ROLES[name]:
                    return str(name)
        return None


def metrics_payload() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST


def const_eq(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())
