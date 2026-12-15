# TEAM

| Họ tên | MSSV | GitHub | Vai chính | Vai phụ |
|---|---|---|---|---|
| Nguyễn Minh Phương | 2A202603997 | `minhphuong150505` | Platform (compose, Makefile, env, LiteLLM, vLLM) + Agent & Sandbox (`agent-api`, `sandbox-runner`) | Tích hợp cuối (`make up`), Báo cáo |
| Đỗ Cao Cường | 2A202603612 | `cuongdc03` | Data & Lakehouse (Postgres/pgvector, MinIO/RustFS, Qdrant, CDC/Kafka/Debezium, Airflow, Delta pipeline, RAG ingest) | Báo cáo phần Data/Lakehouse |
| Phạm Tuấn Cường | 2A202603584 | `Ptuancuong` | Gateway/MCP/A2A (JWT/RBAC, 3 MCP server, `research-agent`) + Observability (Prometheus, Grafana, Langfuse) | Bộ test chấp nhận (`make test`, `make verify`), Báo cáo |

Vai gợi ý (nhóm 3 người gộp bớt, nhóm 6 người tách riêng):
- **Platform**: compose, mạng, volume, healthcheck, `make up`, secret/env.
- **Data**: Postgres, dữ liệu mẫu, Debezium, Kafka, Airflow, Delta, contract, lineage, Qdrant.
- **Gateway/Tools**: LiteLLM, JWT/RBAC, 3 MCP server, A2A research agent.
- **Agent**: Agent API, bộ nhớ, duyệt người, idempotency, prompt, sandbox-runner.
- **Observability**: Prometheus, SLO, Grafana, Langfuse, bộ test chấp nhận.
- **Tích hợp/Báo cáo** (nhóm lớn): `make up`/`make test`, báo cáo, demo.
