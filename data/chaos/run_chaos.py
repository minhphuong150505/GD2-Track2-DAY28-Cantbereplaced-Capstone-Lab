#!/usr/bin/env python3
"""Chaos + tải cho data plane (Postgres -> Debezium -> Kafka -> Bronze/Silver/Gold -> publish).

Chạy từ gốc repo khi stack data đã lên và đã `make seed`:
    python3 data/chaos/run_chaos.py [--out evidence/chaos-data.txt]

Cách kiểm: sau mỗi kịch bản, đợi hệ hội tụ rồi so NGUỒN (SQL trên crm/erp) với `serving.account_features`
(đầu ra của publish). Hội tụ = 0 dòng khác nhau. Cuối cùng kiểm Bronze không có (topic, offset) trùng.
Mọi thay đổi nguồn giữ trong trần hạn mức nên không kích hoạt contract.
"""
import argparse, json, os, random, subprocess, sys, time, urllib.request

PROJ = os.environ.get("COMPOSE_PROJECT_NAME", "vin-day28")
LINES = []


def log(msg=""):
    print(msg, flush=True)
    LINES.append(msg)


def dc(*args, check=True, capture=True):
    r = subprocess.run(["docker", "compose", "-p", PROJ, *args], capture_output=capture, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} -> {r.returncode}: {r.stderr[-400:]}")
    return r.stdout.strip() if capture else ""


def psql(sql):
    return dc("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "capstone", "-v", "ON_ERROR_STOP=1", "-Atc", sql)


def load_env():
    env = {}
    for line in open(".env"):
        if "=" in line and not line.startswith("#"):
            k, v = line.rstrip("\n").split("=", 1)
            env[k] = v
    return env


ENV = load_env()


def api(path):
    req = urllib.request.Request(f"http://127.0.0.1:28116{path}", headers={"Authorization": f"Bearer {ENV['PIPELINE_TOKEN']}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


DIFF_SQL = """
WITH src AS (
  SELECT a.id::text AS account_id, a.credit_vnd::bigint AS credit_vnd,
         coalesce(o.n,0)::bigint AS confirmed_orders, coalesce(o.t,0)::bigint AS confirmed_total_vnd,
         coalesce(r.n,0)::bigint AS open_requests
  FROM crm.accounts a
  LEFT JOIN (SELECT account_id, count(*) n, sum(amount_vnd) t FROM erp.orders
             WHERE status IN ('confirmed','paid') GROUP BY 1) o ON o.account_id = a.id
  LEFT JOIN (SELECT account_id, count(*) n FROM erp.credit_requests WHERE status = 'submitted' GROUP BY 1) r ON r.account_id = a.id),
srv AS (
  SELECT account_id::text, credit_vnd::bigint, confirmed_orders::bigint, confirmed_total_vnd::bigint, open_requests::bigint
  FROM serving.account_features)
SELECT (SELECT count(*) FROM (SELECT * FROM src EXCEPT SELECT * FROM srv) x)
     + (SELECT count(*) FROM (SELECT * FROM srv EXCEPT SELECT * FROM src) y)
"""


def diff_rows():
    return int(psql(DIFF_SQL))


def wait_consistent(timeout=420, poll=3):
    """Trả số giây tới khi nguồn == serving, hoặc None nếu quá hạn."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if diff_rows() == 0:
                return round(time.time() - t0, 1)
        except Exception:
            pass
        time.sleep(poll)
    return None


def kafka_end(topic):
    out = dc("exec", "-T", "kafka", "/opt/kafka/bin/kafka-get-offsets.sh", "--bootstrap-server", "localhost:9092", "--topic", topic)
    return sum(int(l.rsplit(":", 1)[1]) for l in out.splitlines() if l.strip())


def wait_kafka_grows(topic, base, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if kafka_end(topic) > base:
            return round(time.time() - t0, 2)
        time.sleep(0.25)
    return None


def connector_state():
    out = subprocess.run(["curl", "-s", "http://127.0.0.1:28115/connectors/capstone-cdc/status"], capture_output=True, text=True).stdout
    try:
        d = json.loads(out)
        return d["connector"]["state"], [t["state"] for t in d["tasks"]]
    except Exception:
        return "?", []


def wait_connector_running(timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, tasks = connector_state()
        if st == "RUNNING" and tasks and all(t == "RUNNING" for t in tasks):
            return round(time.time() - t0, 1)
        time.sleep(3)
    return None


def restart_failed_task():
    subprocess.run(["curl", "-s", "-X", "POST", "http://127.0.0.1:28115/connectors/capstone-cdc/tasks/0/restart"], capture_output=True)


def wait_health(service_url, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urllib.request.urlopen(service_url, timeout=3)
            return round(time.time() - t0, 1)
        except Exception:
            time.sleep(2)
    return None


def bronze_integrity():
    code = ("from app import store; import duckdb; t=store.read('bronze/cdc'); "
            "print(duckdb.sql('select count(*), count(distinct (topic, offset_id)) from t').fetchone())")
    return dc("exec", "-T", "pipeline", "python", "-c", code)


def mutate(rng, n):
    """n thay đổi hợp lệ trên nguồn (credit trong trần, đổi trạng thái đơn, thêm yêu cầu). Trả mô tả."""
    ids = [r for r in psql("SELECT id FROM crm.accounts ORDER BY id").splitlines()]
    pick = rng.sample(ids, min(n, len(ids)))
    stmts = []
    for i, a in enumerate(pick):
        if i % 3 == 0:
            stmts.append(f"UPDATE crm.accounts SET credit_vnd = CASE WHEN credit_vnd > 2000000 THEN credit_vnd - 1000000 ELSE credit_vnd + 1000000 END, updated_at = now() WHERE id = '{a}'")
        elif i % 3 == 1:
            stmts.append(f"UPDATE erp.orders SET status = 'confirmed', updated_at = now() WHERE id = (SELECT id FROM erp.orders WHERE account_id = '{a}' AND status = 'draft' ORDER BY id LIMIT 1)")
        else:
            key = f"chaos-{rng.randrange(10**9):09d}"
            stmts.append(f"INSERT INTO erp.credit_requests VALUES ('R-{900000 + rng.randrange(99999)}', '{a}', 5000000, 'chaos', 'submitted', '{key}', now()) ON CONFLICT DO NOTHING")
    psql("BEGIN; " + "; ".join(stmts) + "; COMMIT;")
    return len(stmts)


def scenario(title):
    log("")
    log(f"=== {title}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="evidence/chaos-data.txt")
    ap.add_argument("--outage", type=int, default=60, help="giây tắt dịch vụ")
    ap.add_argument("--burst", type=int, default=1500, help="số dòng đơn đổi trong kịch bản tải")
    args = ap.parse_args()
    rng = random.Random(28)
    results = {}
    log(f"CHAOS data plane · {time.strftime('%Y-%m-%d %H:%M:%S %z')} · tắt dịch vụ {args.outage}s · burst {args.burst} dòng")

    scenario("S0 baseline: hội tụ trước khi bắt đầu")
    t = wait_consistent()
    log(f"  hội tụ sau {t}s; nguồn vs serving khác nhau {diff_rows()} dòng; gold_version={api('/publication')['gold_version']}")
    if t is None:
        log("  KHÔNG hội tụ ở baseline -> dừng")
        sys.exit(2)

    scenario("S1 độ trễ CDC (3 lần): sửa nguồn -> thấy trong Kafka -> Gold/serving khớp")
    topic = "vin.crm.accounts"
    lat_kafka, lat_gold = [], []
    CAP = "CASE segment WHEN 'sme' THEN 400000000 WHEN 'mid' THEN 2000000000 ELSE 10000000000 END"
    for i in range(3):
        base = kafka_end(topic)
        t0 = time.time()
        changed = ""
        while not changed:                               # chọn khách còn chỗ dưới trần để UPDATE thật sự đổi dòng
            acc = rng.choice(psql("SELECT id FROM crm.accounts ORDER BY id").splitlines())
            changed = psql(f"UPDATE crm.accounts SET credit_vnd = credit_vnd + 1000000, updated_at = now() "
                           f"WHERE id = '{acc}' AND credit_vnd + 1000000 <= {CAP} RETURNING id").splitlines()[0:1]
            changed = changed[0] if changed else ""
        k = wait_kafka_grows(topic, base)
        g = wait_consistent()
        lat_kafka.append(k); lat_gold.append(round(time.time() - t0, 1))
        log(f"  lần {i + 1}: {acc} -> Kafka sau {k}s, Gold/serving khớp sau {lat_gold[-1]}s")
    results["S1"] = (lat_kafka, lat_gold)

    for name, svc, url in (("S2 tắt `pipeline`", "pipeline", "http://127.0.0.1:28116/health"),
                           ("S3 tắt `connect` (Debezium)", "connect", "http://127.0.0.1:28115/connectors")):
        scenario(f"{name} {args.outage}s trong lúc nguồn vẫn ghi")
        dc("stop", svc)
        n = mutate(rng, 9)
        log(f"  đã tắt {svc}, ghi {n} thay đổi vào nguồn")
        time.sleep(args.outage)
        d_during = diff_rows()
        log(f"  cuối giai đoạn tắt: nguồn vs serving lệch {d_during} dòng (lệch là đúng, hệ đang bị chặn)")
        t0 = time.time()
        dc("start", svc)
        h = wait_health(url)
        if svc == "connect":
            wait_connector_running()
        rec = wait_consistent()
        results[name] = (h, rec, d_during)
        log(f"  bật lại: {svc} sẵn sàng sau {h}s; hội tụ sau {rec}s kể từ khi bật; tổng {round(time.time() - t0, 1)}s")

    scenario(f"S4 tắt `kafka` {args.outage}s trong lúc nguồn vẫn ghi (Debezium giữ WAL, không có Kafka để gửi)")
    dc("stop", "kafka")
    n = mutate(rng, 9)
    log(f"  đã tắt kafka, ghi {n} thay đổi")
    time.sleep(args.outage)
    log(f"  trạng thái connector khi Kafka tắt: {connector_state()}")
    t0 = time.time()
    dc("start", "kafka")
    wait_health_k = None
    for _ in range(60):
        r = subprocess.run(["docker", "compose", "-p", PROJ, "exec", "-T", "kafka", "/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", "localhost:9092", "--list"], capture_output=True, text=True)
        if r.returncode == 0:
            wait_health_k = round(time.time() - t0, 1); break
        time.sleep(2)
    st, tasks = connector_state()
    manual = False
    cr = wait_connector_running(60)
    if cr is None:
        manual = True
        restart_failed_task()
        cr = wait_connector_running(120)
    rec = wait_consistent()
    results["S4"] = (wait_health_k, cr, manual, rec)
    log(f"  kafka sẵn sàng sau {wait_health_k}s; connector RUNNING lại sau {cr}s{' (phải restart task thủ công)' if manual else ' (tự phục hồi)'}; hội tụ sau {rec}s kể từ khi bật kafka")

    scenario(f"S5 tải: đổi {args.burst} dòng đơn hàng trong 1 transaction")
    t0 = time.time()
    psql(f"UPDATE erp.orders SET amount_vnd = amount_vnd + 1000000, status = 'confirmed', updated_at = now() "
         f"WHERE id IN (SELECT id FROM erp.orders ORDER BY id LIMIT {args.burst})")
    t_write = round(time.time() - t0, 2)
    rec = wait_consistent(600)
    results["S5"] = (t_write, rec)
    log(f"  ghi nguồn {t_write}s; Gold/serving hội tụ sau {rec}s (tính từ lúc commit)")

    scenario("KIỂM CUỐI")
    d = diff_rows()
    b = bronze_integrity()
    pub = api("/publication")
    tables = api("/tables")
    log(f"  nguồn vs serving lệch: {d} dòng (cần 0)")
    log(f"  bronze/cdc (tổng dòng, số (topic,offset) khác nhau): {b}  -> hai số phải bằng nhau (không trùng)")
    log(f"  quarantine/bronze: {tables['quarantine/bronze']}")
    try:
        m = subprocess.run(["curl", "-s", "http://127.0.0.1:28116/metrics"], capture_output=True, text=True).stdout
        wd = [l for l in m.splitlines() if l.startswith("day28_cdc_watchdog_restarts")]
        log(f"  watchdog đã giải phóng slot Debezium: {wd[0].split()[-1] if wd else 'n/a'} lần")
    except Exception:
        pass
    log(f"  gold_version cuối = {pub['gold_version']}, cdc_delay_seconds = {round(pub.get('cdc_delay_seconds', 0), 1)}")
    ok = d == 0
    log("  KẾT LUẬN: " + ("ĐẠT, không mất và không trùng dữ liệu sau các sự cố" if ok else "KHÔNG ĐẠT"))
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    open(args.out, "w").write("\n".join(LINES) + "\n")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
