"""Kiểm các bất biến: replay, vượt trần, xóa, quarantine. Dùng thư mục cục bộ + nguồn Kafka giả."""
import json, os, tempfile
import pytest
from app import config as C

@pytest.fixture(autouse=True)
def lake(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "LAKE_URI", str(tmp_path))
    monkeypatch.setattr(C, "CONTRACT_PATH", os.path.join(os.path.dirname(__file__), "..", "app", "contract.yaml"))
    from app import steps
    steps.LOG = []
    yield steps

def ev(table, off, kid, op, after=None, ms=1_700_000_000_000):
    topic = C.TOPICS[table]
    key = json.dumps({"id": kid}).encode()
    val = json.dumps({"op": op, "after": after, "source": {"ts_ms": ms}}).encode()
    return (topic, off, key, val)

def acc(i, credit=100_000_000, seg="sme"):
    return {"id": f"C-{i}", "display_name": f"Cty {i}", "region": "Hà Nội", "segment": seg, "status": "active",
            "credit_vnd": credit, "updated_at": "2026-01-01"}

def order(i, a, st="paid", amt=5_000_000):
    return {"id": f"O-{i}", "account_id": f"C-{a}", "amount_vnd": amt, "status": st, "updated_at": "2026-01-01"}

class Src:
    def __init__(self): self.events = {t: [] for t in C.TOPICS.values()}
    def add(self, e): self.events[e[0]].append(e)
    def __call__(self, start):
        return [e for t, o in start.items() for e in self.events[t] if e[1] >= o]

def full(steps, src):
    r = steps.bronze(None, reader=src)
    steps.silver(None); steps.contract(None)
    g = steps.gold(None)
    return r, g

def base(src):
    src.add(ev("accounts", 0, "C-1001", "r", acc(1001)))
    src.add(ev("accounts", 1, "C-1002", "r", acc(1002)))
    src.add(ev("orders", 0, "O-1", "r", order(1, 1001)))
    src.add(ev("orders", 1, "O-2", "r", order(2, 1001, "confirmed", 3_000_000)))
    src.add(ev("orders", 2, "O-3", "r", order(3, 1001, "draft", 9_000_000)))

def test_gold_values(lake):
    s = Src(); base(s); r, g = full(lake, s)
    from app import store
    row = [x for x in store.read("gold/account_facts").to_pylist() if x["account_id"] == "C-1001"][0]
    assert row["confirmed_orders"] == 2 and row["confirmed_total_vnd"] == 8_000_000

def test_replay_idempotent(lake):
    from app import store
    s = Src(); base(s); full(lake, s)
    n, v = store.read("bronze/cdc").num_rows, store.version("gold/account_facts")
    r = lake.bronze(None, reader=s)
    assert r["changed"] is False
    lake.silver(None); lake.contract(None); g = lake.gold(None)
    assert store.read("bronze/cdc").num_rows == n and store.version("gold/account_facts") == v and g["changed"] is False

def test_update_bumps_version(lake):
    from app import store
    s = Src(); base(s); full(lake, s); v = store.version("gold/account_facts")
    s.add(ev("accounts", 2, "C-1001", "u", acc(1001, 200_000_000)))
    full(lake, s)
    assert store.version("gold/account_facts") > v

def test_cap_violation_keeps_gold_then_recovers(lake):
    from app import store, steps
    s = Src(); base(s); full(lake, s); v = store.version("gold/account_facts")
    s.add(ev("accounts", 2, "C-1001", "u", acc(1001, 999_000_000_000)))
    lake.bronze(None, reader=s); lake.silver(None)
    with pytest.raises(steps.ContractViolation) as e:
        lake.contract(None)
    assert e.value.failed[0]["check"] == "accounts_credit_under_segment_cap"
    assert store.version("gold/account_facts") == v and store.list_json("contracts/quarantine")
    s.add(ev("accounts", 3, "C-1001", "u", acc(1001, 300_000_000)))
    full(lake, s)
    assert store.version("gold/account_facts") > v

def test_delete_removes_from_gold(lake):
    from app import store
    s = Src(); base(s); full(lake, s)
    s.add(ev("orders", 3, "O-1", "d")); s.add(ev("orders", 4, "O-2", "d"))
    s.add(ev("accounts", 2, "C-1002", "d"))
    full(lake, s)
    ids = [x["account_id"] for x in store.read("gold/account_facts").to_pylist()]
    assert ids == ["C-1001"]

def test_bad_envelope_quarantined(lake):
    from app import store
    s = Src(); base(s)
    s.add(("vin.crm.accounts", 2, json.dumps({"id": "XX-9"}).encode(), json.dumps({"op": "c", "after": acc(9)}).encode()))
    s.add(("vin.crm.accounts", 3, json.dumps({"id": "C-5"}).encode(), json.dumps({"op": "z", "after": acc(5)}).encode()))
    lake.bronze(None, reader=s)
    assert store.read("quarantine/bronze").num_rows == 2
    assert store.read("bronze/cdc").num_rows == 5
    lake.bronze(None, reader=s)
    assert store.read("quarantine/bronze").num_rows == 2          # replay không nhân đôi

def test_docs_flow(lake):
    from app import store
    d = [{"id": "DOC-CREDIT-01", "title": "t", "content": "c", "category": "credit", "min_role": "viewer"}]
    assert lake.docs_bronze(None, docs=d)["changed"] is True
    assert lake.docs_bronze(None, docs=d)["changed"] is False
    lake.docs_silver(None); lake.docs_contract(None)
    assert store.read("silver/documents").num_rows == 1
    bad = [dict(d[0], min_role="root")]
    lake.docs_bronze(None, docs=bad); lake.docs_silver(None)
    with pytest.raises(lake.ContractViolation):
        lake.docs_contract(None)
    lake.docs_bronze(None, docs=[]); lake.docs_silver(None)
    assert store.read("silver/documents").num_rows == 0

def test_lineage_has_rowcount(lake):
    from app import store
    s = Src(); base(s); lake.bronze("run1", reader=s)
    evs = store.list_json("lineage/")
    assert {e["eventType"] for e in evs} == {"START", "COMPLETE"}
    assert [e for e in evs if e["eventType"] == "COMPLETE"][0]["outputs"][0]["facets"]["outputStatistics"]["rowCount"] == 5


def test_read_cached_reads_once_per_version(lake, monkeypatch):
    """API đọc Gold chỉ kéo bảng khi version đổi; version trả về khớp bảng trả về."""
    from app import store
    from deltalake import DeltaTable
    s = Src(); base(s); full(lake, s)
    store._CACHE.clear()
    calls = {"n": 0}
    real = DeltaTable.to_pyarrow_table
    def counting(self, *a, **k):
        calls["n"] += 1
        return real(self, *a, **k)
    monkeypatch.setattr(DeltaTable, "to_pyarrow_table", counting)
    v1, t1 = store.read_cached("gold/account_facts")
    for _ in range(5):
        v, t = store.read_cached("gold/account_facts")
        assert v == v1 and t is t1
    assert calls["n"] == 1
    s.add(ev("accounts", 2, "C-1001", "u", acc(1001, 222_000_000)))
    full(lake, s)                       # các bước pipeline tự đọc bảng; chỉ đếm phần read_cached
    before = calls["n"]
    v2, t2 = store.read_cached("gold/account_facts")
    assert v2 > v1 and calls["n"] == before + 1
    store.read_cached("gold/account_facts")
    assert calls["n"] == before + 1
    assert [r for r in t2.to_pylist() if r["account_id"] == "C-1001"][0]["credit_vnd"] == 222_000_000

def test_read_cached_missing_table(lake):
    from app import store
    assert store.read_cached("gold/does_not_exist") == (-1, None)


def test_watchdog_decide():
    from app.watchdog import decide
    # decide(active_pid, heartbeat_age, topic_stalled_for, now, last_action, kafka_up)
    assert decide(None, 500, 500, 1000, 0) == "ok"                       # không có walsender (connect đang tắt)
    assert decide(123, 10, 5, 1000, 0) == "ok"                           # khỏe: heartbeat mới, topic heartbeat còn tăng
    assert decide(123, 200, None, 1000, 0) == "heal"                     # heartbeat DB cũ + slot active
    assert decide(123, 2, 120, 1000, 0) == "heal"                        # heartbeat DB khỏe nhưng topic đứng yên (ca đã gặp)
    assert decide(123, 2, 20, 1000, 0) == "ok"                           # mới đứng yên 20 s: chưa kết luận
    assert decide(123, 2, None, 1000, 0) == "ok"                         # chưa có số đo topic: không chữa
    assert decide(123, 200, 200, 1000, 0, kafka_up=False) == "ok"        # Kafka chưa lên: không chữa (task mới giữ producer hỏng)
    assert decide(123, 200, 200, 1000, 950) == "ok"                      # trong cooldown
    assert decide(123, 200, 200, 1000, 800) == "heal"                    # hết cooldown
