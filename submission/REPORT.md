# Báo cáo nhóm · Capstone Day 28 · Trợ lý dữ liệu nội bộ

## 1. Tổng quan
- **Kiến trúc triển khai:** Dựng theo đúng 4 mặt phẳng trong đặc tả (Dữ liệu, Agent, Quan sát, Hạ tầng) dưới Compose project `vin-day28` gồm 22 service, chia profile (`core`, `data`, `agents`, `observability`, `all`) và 5 mạng (`core-net`, `agents-net`, `obs-net`, `sandbox-net` nội bộ, `models` nội bộ).
- **Khác biệt so với đặc tả & lý do:**
  - `config/litellm/config.yaml` bổ sung `api_base: os.environ/LLM_API_BASE` để hỗ trợ gateway OpenAI-compatible dùng chung của nhóm (nhưng vẫn tương thích hoàn toàn khi giảng viên đổi `LLM_MODEL` / `LLM_API_KEY` trong `.llm.env`).
  - `Makefile` bổ sung thêm mục tiêu `make test-unit` và `make check` (chạy tách biệt pytest từng service + `docker compose config --quiet` + quét lộ bí mật) để tự kiểm trước khi merge PR.
  - _(cuongdc03 / Ptuancuong bổ sung khác biệt phần Data / MCP / Observability nếu có)_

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
- **3 lần chạy `make test` (bộ chấp nhận 10 case):** _(chờ `Ptuancuong` hoàn thiện `tests/acceptance/run_acceptance.py` và chạy tích hợp CP7)_.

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
_(Ptuancuong điền chi tiết Prometheus 10/10 targets, SLO rules, Grafana >= 12 panels, Langfuse trace + ảnh chụp)_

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
4. _(cuongdc03 / Ptuancuong bổ sung thêm ít nhất 2 lỗi thật đã gặp)_

## 10. Hạn chế chưa làm / chưa kiểm chứng
- Phần Platform + Agent/Sandbox đã hoàn thiện code, Dockerfile, cấu hình và unit test (7/7 passed), nhưng **chưa chạy kiểm chứng tích hợp end-to-end 22 container** do đang chờ hoàn thiện nhánh MCP/A2A/Observability và bộ `make test` của `Ptuancuong`.
- Chưa đo `docker stats` thực tế sau khi dựng toàn bộ 22 container và chưa chạy thử `vllm-embedding` với mô hình tải về trên máy này.

## 11. Đóng góp từng thành viên (khớp lịch sử git)
- **Nguyễn Minh Phương (`2A202603997`, `@minhphuong150505`) — Platform + Agent & Sandbox:**
  - Phân công vai trò trong `TEAM.md` (`8b61634`).
  - **PR #2 (`feat/platform`):** Xây dựng `docker-compose.yml` (22 service, 5 network, 4 profile), `Makefile`, `config/litellm/config.yaml`, `scripts/init-env.sh`, `scripts/download-models.sh`, `scripts/provision-litellm-keys.sh`, `.llm.env.example`; review & đồng bộ tích hợp với PR #1 (`cebb849`, `f2d02c4`).
  - **PR #3 (`feat/agent-sandbox`):** Xây dựng `services/sandbox-runner` (4 unit tests) và `services/agent-api` (3 unit tests) theo TDD; hỗ trợ `LLM_API_BASE` trong LiteLLM; bổ sung `make check` (`074aa27`, `a4c90b3`, `8019468`).
- **Đỗ Cao Cường (`2A202603612`, `@cuongdc03`) — Data & Lakehouse:**
  - **PR #1 (`data/lakehouse`):** Init SQL 5 DB/roles/pgvector, generator dữ liệu xác định, Debezium connector + register script, pipeline 9 bước + contract YAML + quarantine + lineage (8 unit tests), 2 DAG Airflow.
- **`@Ptuancuong` — Gateway/MCP/A2A + Observability & Acceptance Tests:**
  - _(Ptuancuong điền Họ tên, MSSV và các PR/commit đã thực hiện)_
