import hmac, os
import duckdb
from fastapi import FastAPI, Header, HTTPException, Depends
from fastapi.responses import JSONResponse, Response
from prometheus_client import Counter, Gauge, generate_latest, CONTENT_TYPE_LATEST
from pydantic import BaseModel
from . import config as C, store, steps, watchdog

app = FastAPI(title="day28-pipeline")

@app.on_event("startup")
def start_watchdog():
    if C.PG_DSN and os.environ.get("CDC_WATCHDOG", "1") == "1":
        watchdog.start(C.PG_DSN)

@app.on_event("startup")
def ensure_buckets():
    """Tạo bucket S3 (lake, artifacts, langfuse) nếu chưa có: không dùng được image mc."""
    if not store.is_s3():
        return
    import time
    s3 = store._s3()
    for _ in range(30):
        try:
            have = {b["Name"] for b in s3.list_buckets()["Buckets"]}
            for b in ("lake", "artifacts", "langfuse"):
                if b not in have:
                    s3.create_bucket(Bucket=b)
            return
        except Exception:
            time.sleep(2)
STEPS_TOTAL = Counter("day28_pipeline_steps_total", "Số lần chạy bước", ["step", "outcome"])
G_VER = Gauge("day28_pipeline_gold_version", "Phiên bản Gold đã công bố")
G_PUB = Gauge("day28_pipeline_published_seconds", "Giây kể từ lần công bố gần nhất")
G_DELAY = Gauge("day28_pipeline_cdc_delay_seconds", "Độ trễ CDC")
G_WD = Gauge("day28_cdc_watchdog_restarts", "Số lần watchdog giải phóng slot Debezium bị kẹt")
G_HB = Gauge("day28_cdc_heartbeat_age_seconds", "Tuổi của heartbeat Debezium (ops.heartbeat)")
CONTRACT_FAIL = Counter("day28_pipeline_contract_failures_total", "Check contract vi phạm", ["check"])

def auth(authorization: str = Header(default="")):
    tok = authorization.removeprefix("Bearer ").strip()
    if not C.PIPELINE_TOKEN or not hmac.compare_digest(tok, C.PIPELINE_TOKEN):
        raise HTTPException(401, "token không hợp lệ")

class Body(BaseModel):
    airflow_run_id: str | None = None

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/steps/{step}", dependencies=[Depends(auth)])
def run_step(step: str, body: Body):
    fn = steps.STEPS.get(step)
    if not fn:
        raise HTTPException(404, "bước không tồn tại")
    try:
        out = fn(body.airflow_run_id)
    except steps.ContractViolation as e:
        STEPS_TOTAL.labels(step, "contract_violation").inc()
        for f in e.failed:
            CONTRACT_FAIL.labels(f["check"]).inc()
        return JSONResponse(status_code=422, content={"message": "vi phạm data contract", "failed": e.failed})
    except Exception as e:
        STEPS_TOTAL.labels(step, "error").inc()
        raise HTTPException(500, f"{type(e).__name__}: {e}")
    STEPS_TOTAL.labels(step, "ok").inc()
    if step == "publish" and out.get("gold_version") is not None:
        G_VER.set(out["gold_version"])
    return out

@app.get("/publication", dependencies=[Depends(auth)])
def publication():
    m = store.get_json("manifests/latest.json")
    if not m:
        raise HTTPException(404, "chưa công bố")
    return m

def _published_version():
    m = store.get_json("manifests/latest.json")
    return m["gold_version"] if m else None

@app.get("/facts/{account_id}", dependencies=[Depends(auth)])
def facts(account_id: str):
    v, t = store.read_cached("gold/account_facts")
    if t is None:
        raise HTTPException(404, "Gold chưa có")
    r = duckdb.execute("SELECT * FROM t WHERE account_id = ?", [account_id]).fetch_arrow_table().to_pylist()
    if not r:
        raise HTTPException(404, "không có khách hàng")
    return {**r[0], "gold_version": v}

@app.get("/gold/region_summary", dependencies=[Depends(auth)])
def region_summary():
    v, t = store.read_cached("gold/account_facts")      # version công bố = version của account_facts
    _, rs = store.read_cached("gold/region_summary")
    if t is None or rs is None:
        raise HTTPException(404, "Gold chưa có")
    return {"gold_version": v, "rows": rs.to_pylist()}

@app.get("/tables", dependencies=[Depends(auth)])
def tables():
    out = {}
    for p in ("bronze/cdc", "bronze/documents", "silver/accounts", "silver/orders", "silver/credit_requests", "silver/documents",
              "gold/account_facts", "gold/region_summary", "quarantine/bronze"):
        v, t = store.read_cached(p)
        out[p] = {"version": v, "rows": t.num_rows if t is not None else 0}
    return out

@app.get("/lineage/events", dependencies=[Depends(auth)])
def lineage_events(limit: int = 20):
    return store.list_json("lineage/", min(max(limit, 1), 200))

@app.get("/metrics")
def metrics():
    import time
    m = store.get_json("manifests/latest.json")
    if m:
        G_VER.set(m["gold_version"])
        from datetime import datetime
        G_PUB.set(max(0, time.time() - datetime.fromisoformat(m["published_at"]).timestamp()))
    G_WD.set(watchdog.STATE["restarts"])
    if watchdog.STATE["last_age"] is not None:
        G_HB.set(watchdog.STATE["last_age"])
    try:
        G_DELAY.set(steps.cdc_delay())
    except Exception:
        pass
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
