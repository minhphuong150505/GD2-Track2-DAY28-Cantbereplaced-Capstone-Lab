# Capstone Day 28 · Trợ lý dữ liệu nội bộ (Nhóm 3 thành viên)

Nền tảng trợ lý dữ liệu nội bộ chạy bằng Docker Compose (`vin-day28`, 22 container): CDC Postgres -> Kafka -> Delta Lakehouse (RustFS/S3 + Airflow) -> Qdrant RAG (embed qua LiteLLM -> `vllm-embedding` 384 chiều) -> 3 MCP server + A2A `research-agent` + `agent-api` (LangGraph + HITL + Postgres checkpointer) + `sandbox-runner` + Prometheus/Grafana/Langfuse.

## Chạy từ máy trống (<= 10 lệnh)

```bash
git clone https://github.com/minhphuong150505/K5-Track2-DAY28-Cantbereplaced-Capstone-Lab.git
cd K5-Track2-DAY28-Cantbereplaced-Capstone-Lab
cp .llm.env.example .llm.env && chmod 600 .llm.env
# Điền LLM_API_KEY, LLM_MODEL (và LLM_API_BASE nếu dùng gateway tùy chỉnh) vào .llm.env
make up          # Tự sinh .env (600), tải mô hình embedding, dựng 22 container & nạp seed
make verify      # Kiểm tra sức khỏe toàn bộ CP1–CP6 (41/41)
make test        # Chạy bộ test chấp nhận 10 case (hoặc make test3 cho 3 lần liên tiếp)
make status      # Xem trạng thái 22 container
make stop        # Dừng toàn bộ hệ thống
```

> Lưu ý: Không commit `.env` hay `.llm.env`. Toàn bộ cổng chỉ bind `127.0.0.1`.

## Bảng cổng (127.0.0.1)

| Cổng | Service | Mục đích |
|---|---|---|
| `28101` | `agent-api` | API trợ lý (`/chat`, `/chat/resume`, `/auth/login`, `/tools/call`, `/metrics`) |
| `28102` | `airflow-webserver` | Giao diện Airflow (`cdc_lakehouse`, `documents_to_qdrant`) |
| `28103` / `28104` | `minio` (`rustfs:1.0.7`) | S3 API / Console (bucket `lake`, `artifacts`, `langfuse`) |
| `28105` | `grafana` | Dashboard quan sát (17 panel) |
| `28106` | `prometheus` | Thu thập metrics (10/10 target) & SLO alerts |
| `28107` | `qdrant` | Vector DB (`docs`, lọc `min_role`) |
| `28108` | `litellm` | LLM & Embedding gateway (alias `llm`, `embed`, `/mcp`, `/metrics/`) |
| `28109` | `langfuse-web` | Trace `agent-chat` & LiteLLM |
| `28111` | `research-agent` | A2A agent (`/.well-known/agent-card.json`) |
| `28112` | `mcp-data` | MCP CRM/ERP/Gold/Lineage |
| `28113` | `mcp-knowledge` | MCP tài liệu chính sách (Qdrant + LiteLLM embed) |
| `28114` | `mcp-actions` | MCP tạo yêu cầu nâng hạn mức (idempotent) |
| `28115` | `connect` | Debezium Connect REST API |
| `28116` | `pipeline` | Pipeline Lakehouse 9 bước + Gold serving API |

## Thành viên & Vai trò (chi tiết tại [TEAM.md](TEAM.md))

| Họ tên | MSSV | GitHub | Vai chính |
|---|---|---|---|
| Nguyễn Minh Phương | 2A202603997 | `minhphuong150505` | Platform (`docker-compose.yml`, `Makefile`, LiteLLM, `vllm-embedding`, env/model scripts) + `agent-api` + `sandbox-runner` |
| Đỗ Cao Cường | 2A202603612 | `cuongdc03` | Data & Lakehouse (Postgres/pgvector, seed, Debezium/Kafka, Airflow, Delta pipeline 9 bước, contract/quarantine, RustFS, CP3) |
| Phạm Tuấn Cường | 2A202603584 | `Ptuancuong` | Gateway/MCP/A2A (3 MCP server, `research-agent`, JWT/RBAC) + Observability (Prometheus, SLO, Grafana, Langfuse) + Bộ test chấp nhận (`make test`, `scripts/verify.sh`) |

## Tài liệu & Báo cáo nộp
- Báo cáo nhóm: [submission/REPORT.md](submission/REPORT.md)
- Bằng chứng thật (CP3, CP6 Grafana/Langfuse, CP7 3 lần chạy `make test`): [evidence/](evidence/)
- Đặc tả gốc: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SERVICES.md](docs/SERVICES.md), [docs/API-SPEC.md](docs/API-SPEC.md), [tests/ACCEPTANCE.md](tests/ACCEPTANCE.md)
