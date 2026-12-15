from __future__ import annotations

import hashlib
import re

ACCOUNT_ID_RE = re.compile(r"^C-\d+$")
MAX_CREDIT_VND = 5_000_000_000


def validate_credit_request_args(
    account_id: str,
    requested_vnd: int,
    reason: str,
) -> str | None:
    if not account_id or not ACCOUNT_ID_RE.match(account_id.strip()):
        return "THAM SỐ KHÔNG HỢP LỆ: account_id phải có dạng C-<số>."
    if not isinstance(requested_vnd, (int, float)) or requested_vnd <= 0 or requested_vnd > MAX_CREDIT_VND:
        return f"THAM SỐ KHÔNG HỢP LỆ: requested_vnd phải > 0 và <= {MAX_CREDIT_VND}."
    if not reason or not reason.strip():
        return "THAM SỐ KHÔNG HỢP LỆ: thiếu lý do nâng hạn mức."
    return None


def compute_idempotency_key(
    thread_key: str,
    account_id: str,
    requested_vnd: int,
    reason: str,
) -> str:
    raw = f"{thread_key}|{account_id.strip()}|{int(requested_vnd)}|{reason.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
