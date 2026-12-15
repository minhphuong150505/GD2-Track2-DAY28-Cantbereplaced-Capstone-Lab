"""mcp-data: công cụ chỉ-đọc trên CRM/ERP (Postgres) và Gold (qua API pipeline).

Mọi công cụ: verify JWT riêng (middleware), kiểm vai trò, kiểm tham số, trả dict/list có cấu trúc.
Kết quả lấy từ Gold luôn kèm `gold_version`.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date, datetime
from typing import Any

import httpx
import psycopg
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from app.security import JWTGuardMiddleware, ToolError, guarded, metrics_payload

SERVER = "mcp-data"
ACCOUNT_RE = re.compile(r"^C-[0-9]{1,10}$")
SEGMENTS = {"sme", "mid", "enterprise"}
ERP_STATUS = {"orders": {"draft", "confirmed", "paid"}, "credit_requests": {"submitted", "approved", "rejected"}}

DATASETS: dict[str, dict[str, Any]] = {
    "crm.accounts": {
        "kind": "postgres", "tool": "read_crm",
        "description": "Danh bạ khách hàng (CRM). Một dòng mỗi khách; credit_vnd là hạn mức tín dụng hiện tại (VND).",
        "columns": {"id": "C-<số>", "display_name": "tên công ty", "region": "vùng", "segment": "sme|mid|enterprise",
                    "status": "active|paused|pending", "credit_vnd": "hạn mức VND", "updated_at": "thời điểm sửa"},
    },
    "erp.orders": {
        "kind": "postgres", "tool": "read_erp(kind=orders)",
        "description": "Đơn hàng (ERP). Chỉ analyst/admin được đọc.",
        "columns": {"id": "O-<số>", "account_id": "khách", "amount_vnd": "giá trị VND",
                    "status": "draft|confirmed|paid", "updated_at": "thời điểm sửa"},
    },
    "erp.credit_requests": {
        "kind": "postgres", "tool": "read_erp(kind=credit_requests)",
        "description": "Yêu cầu nâng hạn mức (ERP). Ghi duy nhất qua mcp-actions sau khi người có quyền duyệt.",
        "columns": {"id": "R-<số>", "account_id": "khách", "requested_vnd": "số tiền đề nghị",
                    "reason": "lý do", "status": "submitted|approved|rejected", "idempotency_key": "khóa bất biến",
                    "updated_at": "thời điểm sửa"},
    },
    "gold.account_facts": {
        "kind": "gold", "tool": "query_gold(view=account_facts)",
        "description": "Sự thật đã công bố cho mỗi khách (hạn mức, số đơn xác nhận, tổng giá trị xác nhận, số yêu cầu mở) + gold_version.",
        "columns": {"account_id": "khách", "credit_vnd": "hạn mức", "confirmed_orders": "số đơn xác nhận",
                    "confirmed_total_vnd": "tổng giá trị đơn xác nhận (confirmed + paid)", "open_requests": "số yêu cầu mở"},
    },
    "gold.region_summary": {
        "kind": "gold", "tool": "query_gold(view=region_summary)",
        "description": "Tổng hợp theo vùng, kèm gold_version.",
        "columns": {},
    },
}

mcp = FastMCP(
    SERVER,
    host="0.0.0.0",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _dsn() -> str:
    return os.environ["DATABASE_URL"]


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def _query(sql: str, params: list[Any]) -> list[dict[str, Any]]:
    with psycopg.connect(_dsn(), row_factory=dict_row, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = 5000")
            cur.execute(sql, params)
            return [{k: _jsonable(v) for k, v in r.items()} for r in cur.fetchall()]


def _clamp_limit(limit: int, default: int = 20, maximum: int = 200) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ToolError(f"limit phải là số nguyên từ 1 đến {maximum}.")
    return min(limit, maximum)


def _check_account(account_id: str | None) -> str | None:
    if account_id is None or account_id == "":
        return None
    aid = account_id.strip().upper()
    if not ACCOUNT_RE.match(aid):
        raise ToolError("account_id phải có dạng C-<số>, ví dụ C-1001.")
    return aid


async def _pipeline_get(path: str) -> Any:
    base = os.environ.get("PIPELINE_URL", "http://pipeline:8000").rstrip("/")
    token = os.environ.get("PIPELINE_TOKEN", "")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=5.0)) as client:
            r = await client.get(f"{base}{path}", headers={"Authorization": f"Bearer {token}"})
    except httpx.TimeoutException:
        raise ToolError("Pipeline không phản hồi kịp (quá 45 giây). Thử lại sau.")
    except httpx.HTTPError as exc:
        raise ToolError(f"Không gọi được pipeline: {type(exc).__name__}")
    if r.status_code == 404:
        raise ToolError(f"Không có dữ liệu Gold cho yêu cầu này ({r.json().get('detail', 'not found')}).")
    r.raise_for_status()
    return r.json()


@mcp.tool()
@guarded(SERVER, "describe_dataset")
async def describe_dataset(name: str | None = None) -> dict[str, Any]:
    """Mô tả các tập dữ liệu có thể truy vấn: bảng CRM/ERP và hai view Gold (cột, ý nghĩa, công cụ để đọc).
    Dùng khi chưa biết dữ liệu nào có sẵn hoặc cột nào có nghĩa gì. Với tập Gold còn trả phiên bản và số dòng hiện tại.
    Tham số: name (tùy chọn) = tên tập, ví dụ "crm.accounts" hoặc "gold.account_facts"; bỏ trống để liệt kê tất cả.
    Quyền: mọi vai trò."""
    if name is not None and name not in DATASETS:
        raise ToolError(f"Không có tập dữ liệu '{name}'. Hợp lệ: {', '.join(DATASETS)}.")
    chosen = {name: DATASETS[name]} if name else DATASETS
    out: dict[str, Any] = {"datasets": chosen}
    try:
        tables = await _pipeline_get("/tables")
        out["lakehouse_tables"] = tables
    except Exception as exc:  # mô tả vẫn hữu ích khi pipeline chưa sẵn sàng
        out["lakehouse_tables"] = {"unavailable": type(exc).__name__}
    return out


@mcp.tool()
@guarded(SERVER, "read_crm")
async def read_crm(account_id: str | None = None, region: str | None = None, segment: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Đọc khách hàng trong CRM (nguồn Postgres, dữ liệu mới nhất, chưa qua lakehouse).
    Dùng để tra tên, vùng, phân khúc, trạng thái và HẠN MỨC TÍN DỤNG hiện tại (credit_vnd) của khách.
    Tham số: account_id dạng C-<số> (tra một khách); region (tên vùng, khớp chính xác); segment (sme|mid|enterprise);
    limit 1..200 (mặc định 20). Có thể kết hợp bộ lọc. Quyền: viewer, analyst, admin."""
    aid = _check_account(account_id)
    if segment is not None and segment not in SEGMENTS:
        raise ToolError("segment phải là sme, mid hoặc enterprise.")
    if region is not None and not (1 <= len(region) <= 60):
        raise ToolError("region phải dài 1..60 ký tự.")
    lim = _clamp_limit(limit)
    where, params = [], []
    if aid:
        where.append("id = %s"); params.append(aid)
    if region:
        where.append("region = %s"); params.append(region)
    if segment:
        where.append("segment = %s"); params.append(segment)
    sql = "SELECT id, display_name, region, segment, status, credit_vnd, updated_at FROM crm.accounts"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id LIMIT %s"
    rows = await asyncio.to_thread(_query, sql, params + [lim])
    return {"count": len(rows), "accounts": rows}


@mcp.tool()
@guarded(SERVER, "read_erp")
async def read_erp(account_id: str | None = None, kind: str = "orders", status: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Đọc dữ liệu ERP: đơn hàng (kind="orders") hoặc yêu cầu nâng hạn mức (kind="credit_requests").
    Dùng để xem lịch sử đơn của khách hoặc các yêu cầu hạn mức đã tạo (kể cả để kiểm tra yêu cầu đã tồn tại chưa).
    Tham số: account_id dạng C-<số>; kind = orders | credit_requests; status lọc theo trạng thái
    (orders: draft|confirmed|paid; credit_requests: submitted|approved|rejected); limit 1..200.
    Quyền: CHỈ analyst và admin (viewer bị từ chối)."""
    if kind not in ERP_STATUS:
        raise ToolError("kind phải là 'orders' hoặc 'credit_requests'.")
    if status is not None and status not in ERP_STATUS[kind]:
        raise ToolError(f"status của {kind} phải thuộc: {', '.join(sorted(ERP_STATUS[kind]))}.")
    aid = _check_account(account_id)
    lim = _clamp_limit(limit)
    where, params = [], []
    if aid:
        where.append("account_id = %s"); params.append(aid)
    if status:
        where.append("status = %s"); params.append(status)
    if kind == "orders":
        sql = "SELECT id, account_id, amount_vnd, status, updated_at FROM erp.orders"
    else:
        sql = "SELECT id, account_id, requested_vnd, reason, status, updated_at FROM erp.credit_requests"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC, id LIMIT %s"
    rows = await asyncio.to_thread(_query, sql, params + [lim])
    return {"kind": kind, "count": len(rows), "rows": rows}


@mcp.tool()
@guarded(SERVER, "query_gold")
async def query_gold(view: str = "account_facts", account_id: str | None = None) -> dict[str, Any]:
    """Truy vấn tầng Gold của lakehouse (số liệu đã qua kiểm tra data contract và được công bố). Kết quả LUÔN kèm gold_version.
    Dùng cho doanh thu xác nhận, số đơn xác nhận, số yêu cầu mở của một khách, hoặc tổng hợp theo vùng.
    Tham số: view = account_facts (bắt buộc kèm account_id dạng C-<số>) | region_summary (không cần account_id).
    Khi trả lời người dùng phải nêu gold_version. Quyền: viewer, analyst, admin."""
    if view == "account_facts":
        aid = _check_account(account_id)
        if not aid:
            raise ToolError("view=account_facts cần account_id dạng C-<số>.")
        data = await _pipeline_get(f"/facts/{aid}")
        return {"view": view, "gold_version": data.get("gold_version"), "facts": data}
    if view == "region_summary":
        data = await _pipeline_get("/gold/region_summary")
        return {"view": view, "gold_version": data.get("gold_version"), "rows": data.get("rows", [])}
    raise ToolError("view phải là 'account_facts' hoặc 'region_summary'.")


@mcp.tool()
@guarded(SERVER, "get_lineage")
async def get_lineage(limit: int = 10) -> dict[str, Any]:
    """Lấy nguồn gốc dữ liệu (lineage): phiên bản Gold đang công bố (gold_version, thời điểm, độ trễ CDC)
    và các sự kiện OpenLineage gần nhất của pipeline (bronze -> silver -> contract -> gold -> publish).
    Dùng khi cần nói số liệu Gold đến từ phiên bản nào, từ khi nào. Tham số: limit 1..50 sự kiện (mặc định 10).
    Quyền: viewer, analyst, admin."""
    lim = _clamp_limit(limit, maximum=50)
    publication = await _pipeline_get("/publication")
    events = await _pipeline_get(f"/lineage/events?limit={lim}")
    return {"gold_version": publication.get("gold_version"), "publication": publication, "events": events}


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> Response:
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/metrics", methods=["GET"])
async def metrics(_: Request) -> Response:
    body, ctype = metrics_payload()
    return PlainTextResponse(body, media_type=ctype)


app = JWTGuardMiddleware(mcp.streamable_http_app(), SERVER)
