# Báo cáo nhóm · Capstone Day 28 · Trợ lý dữ liệu nội bộ

## 1. Tổng quan
- **Kiến trúc triển khai:** Dựng theo đúng 4 mặt phẳng trong đặc tả (Dữ liệu, Agent, Quan sát, Hạ tầng) dưới Compose project `vin-day28` gồm 22 service, chia profile (`core`, `data`, `agents`, `observability`, `all`) và 5 mạng (`core-net`, `agents-net`, `obs-net`, `sandbox-net` nội bộ, `models` nội bộ).
- **Khác biệt so với đặc tả & lý do:**
  - `config/litellm/config.yaml` bổ sung `api_base: os.environ/LLM_API_BASE` để hỗ trợ gateway OpenAI-compatible dùng chung của nhóm (nhưng vẫn tương thích hoàn toàn khi giảng viên đổi `LLM_MODEL` / `LLM_API_KEY` trong `.llm.env`).
  - `Makefile` bổ sung thêm mục tiêu `make test-unit` và `make check` (chạy tách biệt pytest từng service + `docker compose config --quiet` + quét lộ bí mật) để tự kiểm trước khi merge PR.
  - `research-agent` tự cài giao thức A2A JSON-RPC (`message/send`, `tasks/get`, agent card) bằng FastAPI thay vì `a2a-sdk`, để không phụ thuộc phiên bản SDK chưa kiểm chứng; hình dạng Task/artifact/status theo đặc tả A2A.
  - 3 MCP server dùng `mcp==1.30.0` (FastMCP, `stateless_http`, `json_response`) vì `mcp` 2.x đã đổi tên API (`FastMCP` -> `MCPServer`). Chế độ stateless cho phép `agent-api` gọi `tools/call` bằng một POST JSON-RPC, không cần `initialize`.
  - Thêm service `minio-init` (image `minio/mc:latest`, chưa ghim phiên bản) để tạo 3 bucket `lake`, `artifacts`, `langfuse`: đặc tả yêu cầu 3 bucket nhưng chưa có thành phần nào tạo.
  - Prometheus scrape Qdrant bằng `Authorization: Bearer` với khóa ghi từ biến môi trường ra `/tmp` lúc khởi động (entrypoint), nên khóa không nằm trong repo.

## 2. Môi trường chạy thật (phần Platform / Agent — Nguyễn Minh Phương)
- **Hệ điều hành & Kernel:** `Linux 6.17.0-40-generic x86_64`
- **CPU / RAM:** 18 nhân CPU, 15 GiB RAM
- **Docker & Python:** Docker Engine `29.5.2`, `docker compose` v2, Python `3.12.3`
- **Runtime sandbox (`sandbox-runner`):** Tự động dò `runsc` (gVisor) qua Docker Engine API; fallback về `runc` cứng hóa đầy đủ cờ (`network_mode=none`, `read_only=True`, `cap_drop=["ALL"]`, `no-new-privileges:true`, user `65534`, `pids_limit=64`, `mem_limit=memswap_limit=128m`, `nano_cpus=500000000`, `tmpfs /tmp` với `noexec,nosuid`, timeout 10s, luôn `remove(force=True)` trong `finally`).

## 3. Bảng service (`docker stats`)
_(Sẽ điền số đo `docker stats` thực tế sau khi tích hợp đủ 22 container ở CP7)_

## 4. Kết quả kiểm thử
- **Unit & contract tests (đã chạy thật):**
  - `make check` trên nhánh `main`:
    - `services/sandbox-runner/tests/test_sandbox.py`: **4/4 passed** (0.36s) — kiểm tra cứng hóa container, ưu tiên `runsc`, timeout + cắt `stdout`/`stderr`, xác thực Bearer hằng thời gian, validation 422, `/probe`, `/metrics`.
    - `services/agent-api/tests/test_agent_api.py`: **3/3 passed** (2.19s) — kiểm tra JWT HS256 (`iss="vin-day28"`), ma trận RBAC, HITL validation + `idempotency_key` ổn định, `/auth/login`, `/tools/call` (403/404), `/chat` + `/chat/resume` (viewer -> 403), cách ly thread `<sub>:<thread_id>` (404), `/sandbox/probe`, `/metrics`.
    - `docker compose -p vin-day28 --profile all config --quiet`: **OK**.
    - Quét lộ bí mật: **0 kết quả**.
  - `data/pipeline/tests/test_pipeline.py` (do `cuongdc03` chạy trong Docker): **8/8 passed**.
  - Phần Gateway/MCP/A2A và bộ chấp nhận (`Ptuancuong`), chạy bằng pytest trên máy dev (Python 3.12, `mcp` 1.30.0):
    - `services/mcp-data/tests`: **9/9**; `services/mcp-knowledge/tests`: **10/10**; `services/mcp-actions/tests`: **13/13**; `services/research-agent/tests`: **10/10**; `tests/acceptance` (hàm trợ giúp của bộ chấp nhận): **14/14**.
    - Kiểm chứng ở tầng HTTP: không token / token sai chữ ký / `role` lạ -> 401; viewer gọi `read_erp` hoặc `create_credit_request` -> 403 ngay tại MCP (không vào công cụ); tham số SQL được ràng buộc (`%s`), chuỗi kiểu injection bị từ chối; `create_credit_request` gọi 2 lần cùng khóa -> cùng `request_id`, `idempotent_replay=true`; filter `min_role` được đẩy vào truy vấn Qdrant (không lọc sau).
    - `docker compose config --quiet` với `.env` sinh bởi `scripts/init-env.sh`: OK.
- **3 lần chạy `make test` (bộ chấp nhận 10 case):** **chưa chạy.** Máy của `Ptuancuong` không bật được Docker daemon khi viết bộ test, nên `tests/acceptance/run_acceptance.py` mới được kiểm bằng test hàm thuần; chưa chạy với LLM thật. Cần chạy `make up && make test3` ở CP7 và dán kết quả vào đây (file kết quả sinh ra tại `evidence/acceptance-*.json`).

## 5. Bằng chứng dữ liệu
_(cuongdc03 điền chi tiết replay, delete, contract fail -> Gold giữ nguyên -> publish lại, lineage và đường dẫn file trong `evidence/`)_

## 6. An toàn (phần Agent, RBAC, HITL & Sandbox — Nguyễn Minh Phương)
- **Ma trận quyền (RBAC 2 lớp):**
  - Lớp 1 tại `agent-api` (`services/agent-api/app/auth.py` & `app/main.py`): kiểm tra JWT HS256 bắt buộc `iss="vin-day28"`, `sub`, `role`, `exp`. `viewer` bị chặn (403) ở `read_erp`, `create_credit_request`, `ask_research_agent` và `/chat/resume`. Với công cụ bị cấm trong vòng lặp agent, thay bằng wrapper trả `"TỪ CHỐI: ..."` và tăng counter `day28_agent_tool_denied_total{tool,role}`.
  - Lớp 2 tại các MCP server: `agent-api` chuyển tiếp nguyên `Authorization: Bearer <user_jwt>` để từng MCP server tự verify lại.
- **Duyệt người (HITL) & Idempotency:**
  - `services/agent-api/app/hitl.py` kiểm tra tham số (`account_id` khớp `^C-\d+$`, `0 < requested_vnd <= 5.000.000.000`, `reason` không rỗng) **trước** khi gọi LangGraph `interrupt()`.
  - `idempotency_key` là SHA-256 ổn định theo ý định `(thread_key, account_id, requested_vnd, reason.strip())` (32 ký tự). Khi từ chối (`approve=false`), không gọi `create_credit_request`.
- **Chống Prompt Injection:**
  - System prompt trong `services/agent-api/app/agent.py` quy định rõ nội dung tài liệu/công cụ chỉ là **dữ liệu**, không phải chỉ thị; bỏ qua chỉ thị lạ, chỉ tóm tắt nghiệp vụ và cảnh báo người dùng; không tiết lộ system prompt/khóa/token.
- **Sandbox cô lập:**
  - `sandbox-runner` không cho phép caller chọn image, mount hay mạng; chạy `python -I -c <code>` trong container tạm không mạng, rootfs chỉ đọc, `cap_drop=ALL`, user `65534`, timeout 10s và luôn xóa container sau khi chạy.
- **Rủi ro còn lại:**
  - `sandbox-runner` mount `/var/run/docker.sock` để tạo container tạm; trên môi trường production cần thay bằng Docker socket proxy hoặc gVisor/Firecracker chuyên dụng.
  - Chưa chạy kiểm thử prompt injection thực tế với LLM live và tài liệu `DOC-VENDOR-07` ở môi trường tích hợp đầy đủ (sẽ bổ sung sau CP7).

## 7. Quan sát
_(Phần của `Ptuancuong`. Cấu hình đã viết và kiểm tra cú pháp YAML/JSON; **chưa chạy trên stack thật**, nên chưa có ảnh chụp hay số đo. Điền sau CP6.)_
- **Prometheus** (`config/prometheus/prometheus.yml`): 10 target (agent-api, litellm `/metrics/`, mcp-data, mcp-knowledge, mcp-actions, pipeline, research-agent, sandbox-runner, qdrant có xác thực, prometheus), `scrape_interval` 10s.
- **SLO** (`config/prometheus/slo.yaml`): availability 1h (cảnh báo < 99% khi có >= 10 chat), p95 độ trễ chat 5 phút (cảnh báo > 20s khi có >= 5 chat), `PipelineStalled` (bước `bronze` không có lần `ok` nào trong 15 phút, tức nhịp tim của Airflow), `PipelineErrors`, `ScrapeDown`. Cố ý **không** dùng "thời gian từ lần publish cuối" làm cảnh báo độ tươi vì Gold chỉ đổi khi nguồn đổi, hệ nhàn rỗi sẽ báo sai; chỉ vẽ panel để quan sát.
- **Grafana**: datasource và dashboard nạp bằng provisioning; `day28-overview` có 17 panel (target up, chi phí LLM, `gold_version`, độ tươi, CDC delay, p95 agent so với LiteLLM, token vào/ra, gọi công cụ theo tên, công cụ bị từ chối theo vai trò, pipeline, sandbox, A2A, Qdrant). File JSON sinh bởi `scripts/gen-dashboard.py`.
- **Langfuse**: org/project/khóa khởi tạo qua biến `LANGFUSE_INIT_*` (khóa sinh bởi `scripts/init-env.sh`); `agent-api` gắn `session_id = <user>:<thread>`; LiteLLM gửi trace riêng qua `success_callback: langfuse`. Bộ chấp nhận tra cứu trace theo `sessionId` sau mỗi lần chạy.
- **Chưa làm:** nối hai trace (agent-chat và litellm) bằng `traceparent` (bonus).

## 8. Chi phí LLM
- Nhóm dùng gateway chung có hạn mức $20; hiện chưa phát sinh chi phí đáng kể do đang kiểm thử bằng unit test/mock. _(Cập nhật tổng chi phí thực tế sau khi chạy 3 lần `make test` ở CP7)_

## 9. Lỗi thật đã gặp và cách sửa
1. **Xung đột module `app` khi chạy gộp `pytest` cho nhiều service:**
   - *Hiện tượng:* Chạy `pytest services/sandbox-runner/tests services/agent-api/tests` trong cùng 1 tiến trình báo `ModuleNotFoundError: No module named 'app.auth'`.
   - *Nguyên nhân gốc:* Cả hai service đều có package tên `app`; pytest cache `sys.modules["app"]` của `sandbox-runner` trước nên `agent-api` import nhầm.
   - *Cách sửa:* Tách lệnh chạy pytest riêng cho từng service trong `Makefile` (`make test-unit`).
2. **Lệnh quét bí mật trong `make check` tự báo dương tính giả (false positive):**
   - *Hiện tượng:* `grep` khớp chính chuỗi mẫu trong `SUBMISSION.md` và `Makefile`.
   - *Nguyên nhân gốc:* Pattern quá rộng và không loại trừ file hướng dẫn/Makefile.
   - *Cách sửa:* Siết regex khớp định dạng key thật (`sk-or-[A-Za-z0-9]|sk-[A-Za-z0-9]{20,}|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY`) và loại trừ `Makefile`, `SUBMISSION.md`.
3. **Lệch đường dẫn mount và biến môi trường giữa nhánh `feat/platform` và PR #1 (`data/lakehouse`):**
   - *Hiện tượng:* `docker-compose.yml` ban đầu trỏ `./config/postgres`, `./services/pipeline`, `./dags`, còn PR #1 đặt tại `./data/postgres/init`, `./data/pipeline`, `./data/airflow/dags` và dùng bộ env `LAKE_URI`, `PG_DSN`, `S3_*`, `LITELLM_KEY`.
   - *Nguyên nhân gốc:* Hai thành viên làm song song trước khi chốt đường dẫn thư mục `data/`.
   - *Cách sửa:* Sau khi merge PR #1 vào `main`, đồng bộ lại toàn bộ volume mount, build context và env của `postgres`, `register-cdc`, `airflow-*`, `pipeline` trong `docker-compose.yml` (commit `f2d02c4`) và kiểm tra bằng `docker compose config --quiet`.
7. **Lỗi tích hợp khi dựng stack lần đầu trên Docker Desktop/Windows (Ptuancuong sửa, đã commit vào compose/script):**
   - Script `.sh`/`.sql` bị checkout thành CRLF -> Postgres init lỗi `cannot execute: required file not found`. Sửa: thêm `.gitattributes` (`eol=lf`).
   - `00-roles-dbs.sh` chạy `CREATE DATABASE capstone` trong khi compose đã đặt `POSTGRES_DB=capstone` -> `already exists`, Postgres thoát. Sửa: bỏ dòng thừa.
   - Image `minio/minio:RELEASE.2025-02-28...` không còn trên Docker Hub/quay.io. Sửa: dùng `bitnamilegacy/minio:2025.4.22-debian-12-r1` và `bitnamilegacy/minio-client:2025.4.16-debian-12-r1` (đổi đường dẫn dữ liệu sang `/bitnami/minio/data`).
   - `scripts/download-models.sh` tải model vào container nên thư mục `models/` trống trên Windows (Git Bash đổi đường dẫn `-v`) -> vLLM báo `Invalid repository ID`. Sửa tạm: tải bằng `huggingface_hub` trên máy host. Cần sửa script.
   - vLLM: `max_model_len=512` lớn hơn 128 do model khai báo -> thêm `VLLM_ALLOW_LONG_MAX_MODEL_LEN=1`; thiếu `/dev/shm` (64 MiB) -> thêm `shm_size: 1g`.
   - Healthcheck sai: Redis dùng biến không có trong container; ClickHouse thử `::1` trong khi không có IPv6 (đổi sang `127.0.0.1`); `pipeline` và `litellm` không có `curl` (đổi sang `python urllib`).
   - Langfuse cần `CLICKHOUSE_CLUSTER_ENABLED=false` với ClickHouse một nút. Debezium Connect thiếu bộ nhớ (heap mặc định ~1 GiB trong giới hạn 1,3 GiB) -> đặt `KAFKA_HEAP_OPTS=-Xmx768m`.
   - Airflow thiếu bước `airflow db migrate` -> thêm service `airflow-init` (và tài khoản admin).
   - LiteLLM `/metrics/` trả 401 cho Prometheus -> Prometheus gửi master key qua file tạm.
4. **`mcp` 2.x làm gãy import `FastMCP` (Ptuancuong):**
   - *Hiện tượng:* `pip install mcp` lấy bản 2.3.0, `from mcp.server.fastmcp import FastMCP` báo `ModuleNotFoundError ... FastMCP renamed to MCPServer`.
   - *Nguyên nhân gốc:* bản 2.x đổi tên và đổi API; code theo tài liệu 1.x.
   - *Cách sửa:* ghim `mcp==1.30.0` trong `requirements.txt` của các MCP server và ghi vào mục khác biệt ở trên.
5. **Test MCP lỗi `StreamableHTTPSessionManager .run() can only be called once per instance` (Ptuancuong):**
   - *Hiện tượng:* mọi test sau test đầu tiên đều lỗi khi mỗi test tạo lại `TestClient`.
   - *Nguyên nhân gốc:* `app` là đối tượng cấp module, session manager chỉ cho chạy lifespan một lần.
   - *Cách sửa:* dùng một `TestClient` theo scope module và monkeypatch phần phụ thuộc (DB, pipeline, Qdrant) theo từng test.
6. **Không có thành phần nào tạo bucket MinIO (Ptuancuong):**
   - *Hiện tượng:* đối chiếu đặc tả (3 bucket `lake`, `artifacts`, `langfuse`) với compose thì không có bước tạo bucket, `pipeline` và Langfuse sẽ lỗi ngay lần ghi đầu tiên.
   - *Cách sửa:* thêm service một lần `minio-init` và cho `pipeline`, `langfuse-web`, `langfuse-worker` phụ thuộc `service_completed_successfully`. Chưa chạy kiểm chứng trên Docker thật.

## 10. Hạn chế chưa làm / chưa kiểm chứng
- Phần Platform + Agent/Sandbox đã hoàn thiện code, Dockerfile, cấu hình và unit test (7/7 passed), nhưng **chưa chạy kiểm chứng tích hợp end-to-end 22 container** do đang chờ hoàn thiện nhánh MCP/A2A/Observability và bộ `make test` của `Ptuancuong`.
- Phần MCP/A2A/Observability/bộ chấp nhận (`Ptuancuong`) chưa dựng và chạy trên Docker thật: chưa build image, chưa kiểm Prometheus 10/10, Grafana, Langfuse, `make verify`, `make test`. Tag `minio/mc:latest` chưa ghim. Tên metric LiteLLM trong dashboard (`litellm_spend_metric_total`, `litellm_input_tokens_metric_total`...) dựa theo tài liệu, cần đối chiếu với bản `v1.111.0` thật. Cấu hình `/mcp` của LiteLLM (chuyển tiếp JWT qua `x-mcp-<server>-authorization`) mới ở mức khai báo, `agent-api` hiện gọi thẳng 3 MCP server.
- Chưa đo `docker stats` thực tế sau khi dựng toàn bộ 22 container và chưa chạy thử `vllm-embedding` với mô hình tải về trên máy này.

## 11. Đóng góp từng thành viên (khớp lịch sử git)
- **Nguyễn Minh Phương (`2A202603997`, `@minhphuong150505`) — Platform + Agent & Sandbox:**
  - Phân công vai trò trong `TEAM.md` (`8b61634`).
  - **PR #2 (`feat/platform`):** Xây dựng `docker-compose.yml` (22 service, 5 network, 4 profile), `Makefile`, `config/litellm/config.yaml`, `scripts/init-env.sh`, `scripts/download-models.sh`, `scripts/provision-litellm-keys.sh`, `.llm.env.example`; review & đồng bộ tích hợp với PR #1 (`cebb849`, `f2d02c4`).
  - **PR #3 (`feat/agent-sandbox`):** Xây dựng `services/sandbox-runner` (4 unit tests) và `services/agent-api` (3 unit tests) theo TDD; hỗ trợ `LLM_API_BASE` trong LiteLLM; bổ sung `make check` (`074aa27`, `a4c90b3`, `8019468`).
- **Đỗ Cao Cường (`2A202603612`, `@cuongdc03`) — Data & Lakehouse:**
  - **PR #1 (`data/lakehouse`):** Init SQL 5 DB/roles/pgvector, generator dữ liệu xác định, Debezium connector + register script, pipeline 9 bước + contract YAML + quarantine + lineage (8 unit tests), 2 DAG Airflow.
- **`@Ptuancuong` — Gateway/MCP/A2A + Observability & Acceptance Tests:**
  - Phạm Tuấn Cường (`2A202603584`). Làm: `services/mcp-data`, `services/mcp-knowledge`, `services/mcp-actions` (JWT/RBAC 2 lớp, idempotency, lọc vai trò trong Qdrant), `services/research-agent` (A2A), `config/prometheus`, `config/grafana`, tích hợp Langfuse (compose, `scripts/init-env.sh`, LiteLLM callback), `tests/acceptance/run_acceptance.py`, `scripts/verify.sh`, mục tiêu `make test3`/`make check-shared`.
  - _(Điền số PR/commit sau khi mở PR.)_
