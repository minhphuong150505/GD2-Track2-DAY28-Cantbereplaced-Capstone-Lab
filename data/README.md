# Data & Lakehouse (phần của cuongdc03)

- `postgres/init/` : vai trò, DB, schema `crm/erp/serving`, publication `day28_publication` (mount vào `/docker-entrypoint-initdb.d`, cần các biến `*_PASSWORD` trong env của container).
- `generator/generate.py --seed 28 --out data/generated` : sinh `seed.sql` + `documents.json` (43 tài liệu, có DOC-VENDOR-07 "độc") + `CHECKSUM`. Cùng seed -> cùng checksum.
- `debezium/` : `connector.json` (topic `vin.<schema>.<table>`) và `register.sh` (PUT idempotent).

Nạp dữ liệu: `psql -d capstone -f data/generated/seed.sql` (làm sau khi init, trước khi đăng ký connector để snapshot lấy đủ dòng).
Quyết định định nghĩa: `confirmed_total_vnd` = tổng đơn `confirmed` + `paid`.

## Pipeline (`pipeline/`) và DAG (`airflow/dags/`)
- `pipeline/`: FastAPI + DuckDB + Delta. `docker build data/pipeline`; test: `pytest data/pipeline/tests` (8 test: replay, vượt trần giữ Gold rồi phục hồi, xóa, quarantine, tài liệu, lineage).
- Env cần: `LAKE_URI=s3://lake`, `S3_ENDPOINT/S3_ACCESS_KEY/S3_SECRET_KEY`, `KAFKA_BOOTSTRAP`, `PG_DSN` (role `ingest`), `QDRANT_URL/QDRANT_API_KEY`, `LITELLM_URL/LITELLM_KEY`, `PIPELINE_TOKEN`, mount `documents.json` tại `DOCS_PATH`.
- Airflow cần `requests` và env `PIPELINE_TOKEN`; DAG `cdc_lakehouse` (mỗi phút) và `documents_to_qdrant` (5 phút).
- Chưa thử trên Kafka/MinIO/Qdrant/Airflow thật (cần compose của Platform).

## Chaos / tải (`chaos/run_chaos.py`)
`python3 data/chaos/run_chaos.py` (stack data đã lên, đã `make seed`): đo độ trễ CDC, tắt `pipeline`/`connect`/`kafka` 60 s, tải 1500 dòng, rồi so nguồn với `serving.account_features` và kiểm Bronze không trùng. Kết quả: `evidence/chaos-data.txt`.
Watchdog (`pipeline/app/watchdog.py`) tự chữa Debezium kẹt giữ slot sau khi Kafka tắt-bật; cần heartbeat Debezium (`ops.heartbeat`, đã có trong `postgres/init` và `debezium/connector.json`).
