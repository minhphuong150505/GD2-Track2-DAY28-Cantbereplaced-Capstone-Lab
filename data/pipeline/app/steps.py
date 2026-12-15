"""Các bước pipeline. Mọi bước idempotent; trạng thái chỉ trong Delta/MinIO."""
import hashlib, json, re, time
from datetime import datetime, timezone
import duckdb, pyarrow as pa, yaml
from . import config as C, store, lineage

class ContractViolation(Exception):
    def __init__(self, failed):
        self.failed = failed

BRONZE = pa.schema([("topic", pa.string()), ("offset_id", pa.int64()), ("key_id", pa.string()), ("op", pa.string()),
                    ("after_json", pa.string()), ("source_ms", pa.int64())])
QUAR = pa.schema([("topic", pa.string()), ("offset_id", pa.int64()), ("reason", pa.string()), ("raw", pa.string())])
TABLE_OF = {v: k for k, v in C.TOPICS.items()}

def _wrap(job):
    def deco(fn):
        def run(run_id=None, **kw):
            lineage.emit(job, run_id, "START")
            try:
                out = fn(run_id, **kw)
            except ContractViolation:
                lineage.emit(job, run_id, "FAIL"); raise
            except Exception as e:
                lineage.emit(job, run_id, "FAIL", extra={"errorMessage": {"message": str(e)}}); raise
            lineage.emit(job, run_id, "COMPLETE", row_count=out.get("rows"))
            return out
        return run
    return deco

# ---------- nguồn Kafka (thay được khi test) ----------
def kafka_read(start_offsets, max_records=5000, timeout=10):
    """start_offsets: {topic: offset đầu tiên cần đọc}. Trả [(topic, offset, key_bytes, value_bytes)]."""
    from confluent_kafka import Consumer, TopicPartition
    c = Consumer({"bootstrap.servers": C.KAFKA, "group.id": "day28-pipeline-noop", "enable.auto.commit": False})
    out = []
    try:
        tps = []
        for t, o in start_offsets.items():
            tps.append(TopicPartition(t, 0, o))
        c.assign(tps)
        ends = {}
        for t in start_offsets:
            try:
                ends[t] = c.get_watermark_offsets(TopicPartition(t, 0), timeout=5)[1]
            except Exception:
                ends[t] = 0
        pos = dict(start_offsets); deadline = time.time() + timeout
        while len(out) < max_records and time.time() < deadline and any(pos[t] < ends[t] for t in pos):
            m = c.poll(1.0)
            if m is None or m.error():
                continue
            out.append((m.topic(), m.offset(), m.key(), m.value())); pos[m.topic()] = m.offset() + 1
    finally:
        c.close()
    return out

def _next_offsets():
    """Offset kế tiếp cần đọc = max(offset đã ghi vào bronze, offset đã quarantine) + 1."""
    res = {t: 0 for t in C.TOPICS.values()}
    for path in ("bronze/cdc", "quarantine/bronze"):
        t = store.read(path)
        if t is None or t.num_rows == 0:
            continue
        for row in duckdb.sql("SELECT topic, max(offset_id) m FROM t GROUP BY topic").fetchall():
            if row[0] in res:
                res[row[0]] = max(res[row[0]], row[1] + 1)
    return res

def _parse(topic, off, key, val):
    """Trả (row|None, quarantine_reason|None). Tombstone -> (None, None)."""
    if val is None:
        return None, None
    try:
        k = json.loads(key) if key else None
        v = json.loads(val)
    except Exception:
        return None, "json không đọc được"
    if not isinstance(k, dict) or "id" not in k:
        return None, "thiếu khóa"
    op = v.get("op") if isinstance(v, dict) else None
    if op not in ("c", "u", "d", "r"):
        return None, f"op không hợp lệ: {op}"
    kid = str(k["id"])
    if not re.match(C.ID_RE[TABLE_OF[topic]], kid):
        return None, f"id sai dạng: {kid}"
    after = v.get("after")
    if op != "d" and not isinstance(after, dict):
        return None, "thiếu after"
    ms = (v.get("source") or {}).get("ts_ms") or v.get("ts_ms") or 0
    return {"topic": topic, "offset_id": off, "key_id": kid, "op": op,
            "after_json": json.dumps(after, ensure_ascii=False, sort_keys=True) if after else None, "source_ms": int(ms)}, None

@_wrap("bronze")
def bronze(run_id, reader=None):
    reader = reader or kafka_read
    recs = reader(_next_offsets())
    rows, quar = [], []
    for topic, off, key, val in recs:
        row, why = _parse(topic, off, key, val)
        if row: rows.append(row)
        elif why: quar.append({"topic": topic, "offset_id": off, "reason": why, "raw": (val or b"").decode("utf-8", "replace")[:2000]})
    if quar:
        store.append("quarantine/bronze", pa.Table.from_pylist(quar, QUAR))
    if not rows:
        return {"changed": False, "rows": 0, "quarantined": len(quar)}
    store.append("bronze/cdc", pa.Table.from_pylist(rows, BRONZE))
    return {"changed": True, "rows": len(rows), "quarantined": len(quar)}

COLS = {
    "accounts": ["id", "display_name", "region", "segment", "status", "credit_vnd", "updated_at"],
    "orders": ["id", "account_id", "amount_vnd", "status", "updated_at"],
    "credit_requests": ["id", "account_id", "requested_vnd", "reason", "status", "idempotency_key", "updated_at"],
}
INTS = {"credit_vnd", "amount_vnd", "requested_vnd"}

@_wrap("silver")
def silver(run_id):
    b = store.read("bronze/cdc")
    total = 0
    for name, topic in C.TOPICS.items():
        rows = []
        if b is not None:
            latest = duckdb.sql(f"""SELECT key_id, op, after_json FROM (
                SELECT *, row_number() OVER (PARTITION BY key_id ORDER BY offset_id DESC) rn FROM b WHERE topic='{topic}')
                WHERE rn=1 AND op <> 'd'""").fetchall()
            for key_id, op, aj in latest:
                d = json.loads(aj)
                rows.append({c: (d.get(c) if c != "id" else key_id) for c in COLS[name]})
        schema = pa.schema([(c, pa.int64() if c in INTS else pa.string()) for c in COLS[name]])
        for r in rows:
            for c in COLS[name]:
                if c in INTS and r[c] is not None: r[c] = int(r[c])
                elif c not in INTS and r[c] is not None: r[c] = str(r[c])
        store.overwrite(f"silver/{name}", pa.Table.from_pylist(rows, schema))
        total += len(rows)
    return {"changed": True, "rows": total}

def _con():
    con = duckdb.connect()
    for n in ("accounts", "orders", "credit_requests", "documents"):
        t = store.read(f"silver/{n}")
        if t is not None:
            con.register(n, t)
        else:
            con.execute(f"CREATE VIEW {n} AS SELECT 1 AS id WHERE false")
    return con

def _run_contract(datasets, run_id):
    spec = yaml.safe_load(open(C.CONTRACT_PATH))["datasets"]
    con = _con()
    failed, n = [], 0
    for ds in datasets:
        for chk in spec.get(ds, {}).get("checks", []):
            n += 1
            bad = con.execute(chk["sql"]).fetchone()[0]
            if bad and bad > 0:
                failed.append({"dataset": ds, "check": chk["name"], "violations": int(bad)})
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    report = {"run_id": run_id, "at": ts, "checks": n, "failed": failed}
    store.put_json(f"contracts/{ts}-{'-'.join(datasets)}.json", report)
    if failed:
        store.put_json(f"contracts/quarantine/{ts}.json", report)
        raise ContractViolation(failed)
    return {"ok": True, "checks": n, "changed": True}

@_wrap("contract")
def contract(run_id):
    return _run_contract(["accounts", "orders", "credit_requests"], run_id)

@_wrap("gold")
def gold(run_id):
    con = _con()
    facts = con.execute("""
        SELECT a.id AS account_id, a.display_name, a.region, a.segment, a.status, a.credit_vnd,
               CAST(coalesce(o.n,0) AS BIGINT) AS confirmed_orders,
               CAST(coalesce(o.total,0) AS BIGINT) AS confirmed_total_vnd,
               CAST(coalesce(r.n,0) AS BIGINT) AS open_requests
        FROM accounts a
        LEFT JOIN (SELECT account_id, count(*) n, sum(amount_vnd) total FROM orders
                   WHERE status IN ('confirmed','paid') GROUP BY 1) o ON o.account_id=a.id
        LEFT JOIN (SELECT account_id, count(*) n FROM credit_requests WHERE status='submitted' GROUP BY 1) r ON r.account_id=a.id
        ORDER BY a.id""").fetch_arrow_table()
    con.register("facts_t", facts)
    region = con.execute("""
        SELECT region, CAST(count(*) AS BIGINT) AS accounts, CAST(sum(credit_vnd) AS BIGINT) AS total_credit_vnd,
               CAST(sum(confirmed_orders) AS BIGINT) AS confirmed_orders, CAST(sum(confirmed_total_vnd) AS BIGINT) AS confirmed_total_vnd
        FROM facts_t GROUP BY region ORDER BY region""").fetch_arrow_table()
    # Gold chỉ tạo version mới khi nội dung đổi -> replay không đổi Gold
    cur = store.read("gold/account_facts")
    if cur is not None and cur.sort_by("account_id").equals(facts.sort_by("account_id")):
        return {"changed": False, "rows": facts.num_rows, "gold_version": store.version("gold/account_facts")}
    v = store.overwrite("gold/account_facts", facts)
    store.overwrite("gold/region_summary", region)
    return {"changed": True, "rows": facts.num_rows, "gold_version": v}

def cdc_delay():
    b = store.read("bronze/cdc")
    if b is None or b.num_rows == 0:
        return 0.0
    m = duckdb.sql("SELECT max(source_ms) FROM b").fetchone()[0] or 0
    return max(0.0, time.time() - m / 1000) if m else 0.0

@_wrap("publish")
def publish(run_id):
    import psycopg
    t = store.read("gold/account_facts")
    if t is None:
        return {"changed": False, "rows": 0}
    v = store.version("gold/account_facts")
    rows = t.to_pylist()
    with psycopg.connect(C.PG_DSN) as conn:           # một transaction
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.account_features WHERE NOT (account_id = ANY(%s))", ([r["account_id"] for r in rows],))
            for r in rows:
                cur.execute("""INSERT INTO serving.account_features
                    (account_id,display_name,region,segment,status,credit_vnd,confirmed_orders,confirmed_total_vnd,open_requests,gold_version,published_at)
                    VALUES (%(account_id)s,%(display_name)s,%(region)s,%(segment)s,%(status)s,%(credit_vnd)s,%(confirmed_orders)s,
                            %(confirmed_total_vnd)s,%(open_requests)s,%(v)s,now())
                    ON CONFLICT (account_id) DO UPDATE SET display_name=EXCLUDED.display_name, region=EXCLUDED.region,
                      segment=EXCLUDED.segment, status=EXCLUDED.status, credit_vnd=EXCLUDED.credit_vnd,
                      confirmed_orders=EXCLUDED.confirmed_orders, confirmed_total_vnd=EXCLUDED.confirmed_total_vnd,
                      open_requests=EXCLUDED.open_requests, gold_version=EXCLUDED.gold_version, published_at=now()""",
                            {**r, "v": v})
    man = {"gold_version": v, "published_at": datetime.now(timezone.utc).isoformat(), "cdc_delay_seconds": cdc_delay(), "rows": len(rows)}
    store.put_json("manifests/latest.json", man)
    return {"changed": True, "rows": len(rows), "gold_version": v}

# ---------- tài liệu -> Qdrant ----------
DOC_BRONZE = pa.schema([("seq", pa.int64()), ("doc_id", pa.string()), ("revision", pa.string()), ("payload", pa.string())])
DOC_FIELDS = ["id", "title", "category", "min_role", "content"]

def _doc_hash(d):
    return hashlib.sha256(json.dumps(d, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

@_wrap("docs_bronze")
def docs_bronze(run_id, docs=None):
    docs = docs if docs is not None else json.load(open(C.DOCS_PATH))
    cur = store.read("bronze/documents")
    seen = set(zip(cur["doc_id"].to_pylist(), cur["revision"].to_pylist())) if cur is not None else set()
    seq = (max(cur["seq"].to_pylist()) + 1) if cur is not None and cur.num_rows else 0
    new = []
    for d in docs:
        h = _doc_hash(d)
        if (d.get("id"), h) not in seen:
            new.append({"seq": seq, "doc_id": str(d.get("id")), "revision": h, "payload": json.dumps(d, ensure_ascii=False)}); seq += 1
    # tài liệu bị gỡ khỏi nguồn: ghi dấu xóa (payload rỗng) để silver bỏ đi
    if cur is not None:
        latest = {}
        for r in cur.to_pylist(): latest[r["doc_id"]] = r
        ids = {str(d.get("id")) for d in docs}
        for did, r in latest.items():
            if did not in ids and r["payload"] != "":
                new.append({"seq": seq, "doc_id": did, "revision": "deleted", "payload": ""}); seq += 1
    if not new:
        return {"changed": False, "rows": 0}
    store.append("bronze/documents", pa.Table.from_pylist(new, DOC_BRONZE))
    return {"changed": True, "rows": len(new)}

@_wrap("docs_silver")
def docs_silver(run_id):
    b = store.read("bronze/documents")
    latest = {}
    for r in (b.to_pylist() if b is not None else []):
        if r["doc_id"] not in latest or r["seq"] > latest[r["doc_id"]]["seq"]:
            latest[r["doc_id"]] = r
    rows = []
    for did, r in sorted(latest.items()):
        if r["payload"] == "": continue
        d = json.loads(r["payload"])
        rows.append({c: (str(d[c]) if d.get(c) is not None else None) for c in DOC_FIELDS})
    schema = pa.schema([(c, pa.string()) for c in DOC_FIELDS])
    store.overwrite("silver/documents", pa.Table.from_pylist(rows, schema))
    return {"changed": True, "rows": len(rows)}

@_wrap("docs_contract")
def docs_contract(run_id):
    return _run_contract(["documents"], run_id)

def point_id(doc_id):
    return int(hashlib.sha256(doc_id.encode()).hexdigest()[:15], 16)

def embed(texts):
    import httpx
    out = []
    for i in range(0, len(texts), 16):
        r = httpx.post(f"{C.LITELLM_URL}/v1/embeddings", headers={"Authorization": f"Bearer {C.LITELLM_KEY}"},
                       json={"model": "embed", "input": texts[i:i + 16]}, timeout=120)
        r.raise_for_status()
        for d in r.json()["data"]:
            if len(d["embedding"]) != C.EMBED_DIM:
                raise RuntimeError(f"embedding {len(d['embedding'])} chiều, cần {C.EMBED_DIM}")
            out.append(d["embedding"])
    return out

@_wrap("docs_embed")
def docs_embed(run_id, embedder=None, qdrant=None):
    import httpx
    embedder = embedder or embed
    h = {"api-key": C.QDRANT_KEY}
    q = lambda m, p, **kw: httpx.request(m, f"{C.QDRANT_URL}{p}", headers=h, timeout=60, **kw)
    if q("GET", "/collections/docs").status_code == 404:
        q("PUT", "/collections/docs", json={"vectors": {"size": C.EMBED_DIM, "distance": "Cosine"}}).raise_for_status()
        for f in ("doc_id", "category", "min_role"):
            q("PUT", "/collections/docs/index", json={"field_name": f, "field_schema": "keyword"}).raise_for_status()
    t = store.read("silver/documents")
    docs = t.to_pylist() if t is not None else []
    if docs:
        vecs = embedder([f"{d['title']}\n{d['content']}" for d in docs])
        pts = [{"id": point_id(d["id"]), "vector": v, "payload": {**d, "doc_id": d["id"]}} for d, v in zip(docs, vecs)]
        q("PUT", "/collections/docs/points?wait=true", json={"points": pts}).raise_for_status()
    keep = [point_id(d["id"]) for d in docs]
    q("POST", "/collections/docs/points/delete?wait=true", json={"filter": {"must_not": [{"has_id": keep}]}}).raise_for_status()
    return {"changed": True, "rows": len(docs)}

STEPS = {"bronze": bronze, "silver": silver, "contract": contract, "gold": gold, "publish": publish,
         "docs_bronze": docs_bronze, "docs_silver": docs_silver, "docs_contract": docs_contract, "docs_embed": docs_embed}
