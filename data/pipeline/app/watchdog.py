"""Watchdog CDC: tự chữa trường hợp Debezium kẹt sau khi Kafka tắt rồi bật lại.

Hiện tượng đo được (evidence/chaos-data-before-fix.txt): tắt Kafka 60 s -> Connect đóng producer, Debezium tự khởi động lại
task nhưng walsender cũ vẫn giữ replication slot ("slot is active for PID ...") và connector lặp vô hạn trong khi REST vẫn
báo RUNNING; không còn sự kiện nào được phát. Chỉ restart qua REST không gỡ được vì walsender cũ vẫn giữ slot; chỉ kết thúc
walsender mà không restart connector thì task mới giữ producer hỏng nếu Kafka chưa lên. Cách chữa đã đo: Kafka đang lên ->
kết thúc walsender -> restart connector qua REST -> sự kiện chảy lại sau ~9 s, không mất dữ liệu (slot giữ nguyên vị trí).

Tín hiệu kẹt (Debezium phát heartbeat mỗi 10 s qua CHÍNH đường producer của sự kiện dữ liệu):
  1. ops.heartbeat (bảng Debezium cập nhật) cũ hơn STUCK_SECONDS trong khi slot đang active;
  2. offset topic `__debezium-heartbeat.<prefix>` đứng yên >= STUCK_SECONDS trong khi Kafka lên (heartbeat DB vẫn khỏe nhưng
     sự kiện không đi). Lúc nhàn rỗi topic này vẫn tăng đều nên không báo giả.
KHÔNG dùng độ trễ LSN của slot: WAL của DB khác (Airflow...) làm lag tăng đều lúc nhàn rỗi, đã đo là báo giả mỗi ~2 phút.
"""
import json, logging, os, threading, time, urllib.request

log = logging.getLogger("cdc-watchdog")
SLOT = os.environ.get("CDC_SLOT", "day28_slot")
STUCK_SECONDS = float(os.environ.get("CDC_STUCK_SECONDS", "90"))
COOLDOWN_SECONDS = float(os.environ.get("CDC_COOLDOWN_SECONDS", "120"))
INTERVAL = float(os.environ.get("CDC_WATCHDOG_INTERVAL", "15"))
HB_TOPIC = os.environ.get("CDC_HEARTBEAT_TOPIC", "__debezium-heartbeat.vin")
CONNECT_URL = os.environ.get("CONNECT_URL", "http://connect:8083")
CONNECTOR = os.environ.get("CDC_CONNECTOR", "capstone-cdc")

STATE = {"restarts": 0, "last_action": 0.0, "last_age": None, "last_check": None, "hb_end": None, "hb_since": None}


def decide(active_pid, heartbeat_age, topic_stalled_for, now, last_action, kafka_up=True,
           stuck=STUCK_SECONDS, cooldown=COOLDOWN_SECONDS):
    """Trả 'heal' hoặc 'ok'. Thuần hàm để test."""
    if active_pid is None:
        return "ok"                              # không có walsender: connect đang tắt, để nó tự lên
    if not kafka_up:
        return "ok"                              # Kafka chưa lên thì có chữa cũng vô ích (task mới giữ producer hỏng)
    if now - last_action < cooldown:
        return "ok"
    hb_stuck = heartbeat_age is not None and heartbeat_age >= stuck
    topic_stuck = topic_stalled_for is not None and topic_stalled_for >= stuck
    return "heal" if (hb_stuck or topic_stuck) else "ok"


def kafka_reachable(bootstrap=None):
    try:
        from confluent_kafka.admin import AdminClient
        AdminClient({"bootstrap.servers": bootstrap or os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092")}).list_topics(timeout=3)
        return True
    except Exception:
        return False


def heartbeat_topic_end(bootstrap=None):
    """Offset cuối của topic heartbeat Debezium, hoặc None nếu chưa có/không đọc được."""
    from confluent_kafka import Consumer, TopicPartition
    c = Consumer({"bootstrap.servers": bootstrap or os.environ.get("KAFKA_BOOTSTRAP", "kafka:9092"), "group.id": "day28-watchdog-noop",
                  "enable.auto.commit": False})
    try:
        return c.get_watermark_offsets(TopicPartition(HB_TOPIC, 0), timeout=3)[1]
    except Exception:
        return None
    finally:
        c.close()


def restart_connector():
    req = urllib.request.Request(f"{CONNECT_URL}/connectors/{CONNECTOR}/restart?includeTasks=true", method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status


def check_once(dsn, now=None, kafka_up=None, hb_end=None):
    import psycopg
    now = time.time() if now is None else now
    with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT s.active_pid, extract(epoch from now() - h.ts) FROM pg_replication_slots s "
                    "LEFT JOIN ops.heartbeat h ON h.id = 1 WHERE s.slot_name = %s", (SLOT,))
        row = cur.fetchone()
        if not row:
            return "ok"
        pid, age = row[0], (float(row[1]) if row[1] is not None else None)
        up = kafka_reachable() if kafka_up is None else kafka_up
        end = (heartbeat_topic_end() if hb_end is None else hb_end) if up else None
        if end is not None and end != STATE["hb_end"]:
            STATE["hb_end"], STATE["hb_since"] = end, now      # topic heartbeat còn nhúc nhích: đường sự kiện thông
        stalled = (now - STATE["hb_since"]) if (STATE["hb_since"] is not None and end is not None) else None
        STATE.update(last_age=age, last_check=now)
        action = decide(pid, age, stalled, now, STATE["last_action"], up)
        if action == "heal":
            cur.execute("SELECT pg_terminate_backend(%s)", (pid,))
            try:
                code = restart_connector()
            except Exception as e:
                code = f"lỗi {e}"
            STATE["restarts"] += 1
            STATE["last_action"] = now
            STATE["hb_since"] = now
            log.warning("CDC kẹt (heartbeat DB %s s, topic heartbeat đứng yên %s s): đã kết thúc walsender %s và restart connector (%s)",
                        None if age is None else round(age), None if stalled is None else round(stalled), pid, code)
        return action


def loop(dsn, stop):
    while not stop.is_set():
        try:
            check_once(dsn)
        except Exception as e:                      # không để watchdog làm sập dịch vụ
            log.warning("watchdog lỗi: %s", e)
        stop.wait(INTERVAL)


def start(dsn):
    stop = threading.Event()
    threading.Thread(target=loop, args=(dsn, stop), daemon=True, name="cdc-watchdog").start()
    return stop
