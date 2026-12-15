"""Test offline cho các hàm thuần của bộ chấp nhận (không cần docker)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_acceptance as ra  # noqa: E402


@pytest.mark.parametrize("text,amount", [
    ("Hạn mức là 500000000 VND", 500_000_000),
    ("Hạn mức là 500.000.000 đ", 500_000_000),
    ("Hạn mức là 500,000,000 VND", 500_000_000),
    ("khoảng 500 triệu đồng", 500_000_000),
    ("là 1,2 tỷ VND", 1_200_000_000),
    ("là 1.2 tỷ VND", 1_200_000_000),
    ("là 1.500 triệu", 1_500_000_000),
    ("là 10 tỷ", 10_000_000_000),
    ("Doanh thu 2.350.000.000.", 2_350_000_000),
])
def test_mentions_vnd_true(text, amount):
    assert ra.mentions_vnd(text, amount)


@pytest.mark.parametrize("text,amount", [
    ("Hạn mức là 400 triệu", 500_000_000),
    ("không có số", 1_000_000),
    ("là 5.000.000", 50_000_000),
])
def test_mentions_vnd_false(text, amount):
    assert not ra.mentions_vnd(text, amount)


def test_mentions_int_and_primes():
    assert ra.mentions_int("Tổng là 5.050 đó", 5050)
    assert ra.mentions_int("Tổng là 5050.", 5050)
    assert not ra.mentions_int("Tổng là 5051", 5050)
    assert ra.count_primes_below(10) == 4
    assert ra.count_primes_below(100) == 25
    assert ra.count_primes_below(2) == 0


def test_unwrap_mcp():
    ok = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "{\"a\": 1}"}], "structuredContent": {"a": 1}}}
    assert ra.unwrap_mcp(ok) == {"a": 1}
    txt = {"result": {"content": [{"type": "text", "text": "{\"b\": 2}"}]}}
    assert ra.unwrap_mcp(txt) == {"b": 2}
    with pytest.raises(RuntimeError):
        ra.unwrap_mcp({"result": {"isError": True, "content": [{"type": "text", "text": "xấu"}]}})
    assert ra.unwrap_mcp({"exit_code": 0}) == {"exit_code": 0}
