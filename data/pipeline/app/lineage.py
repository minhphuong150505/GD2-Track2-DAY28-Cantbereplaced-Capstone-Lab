import uuid
from datetime import datetime, timezone
from . import store

NS = "day28"

def emit(job, run_id, event_type, row_count=None, extra=None):
    now = datetime.now(timezone.utc)
    ev = {"eventType": event_type, "eventTime": now.isoformat(), "producer": "day28-pipeline",
          "run": {"runId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run_id}/{job}")) if run_id else str(uuid.uuid4()), "facets": extra or {}},
          "job": {"namespace": NS, "name": job},
          "outputs": [{"namespace": NS, "name": job, "facets": ({"outputStatistics": {"rowCount": row_count}} if row_count is not None else {})}]}
    store.put_json(f"lineage/{now:%Y%m%d}/{now:%H%M%S%f}-{job}-{event_type}.json", ev)
    return ev
