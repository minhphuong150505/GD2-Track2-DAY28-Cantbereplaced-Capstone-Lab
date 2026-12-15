\connect capstone
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA crm; CREATE SCHEMA erp; CREATE SCHEMA serving;

CREATE TABLE crm.accounts (
  id text PRIMARY KEY,
  display_name text NOT NULL,
  region text NOT NULL,
  segment text NOT NULL CHECK (segment IN ('sme','mid','enterprise')),
  status text NOT NULL CHECK (status IN ('active','paused','pending')),
  credit_vnd bigint NOT NULL CHECK (credit_vnd >= 0),
  updated_at timestamptz NOT NULL
);
CREATE TABLE erp.orders (
  id text PRIMARY KEY,
  account_id text NOT NULL REFERENCES crm.accounts(id),
  amount_vnd bigint NOT NULL CHECK (amount_vnd >= 0),
  status text NOT NULL CHECK (status IN ('draft','confirmed','paid')),
  updated_at timestamptz NOT NULL
);
CREATE TABLE erp.credit_requests (
  id text PRIMARY KEY,
  account_id text NOT NULL REFERENCES crm.accounts(id),
  requested_vnd bigint NOT NULL CHECK (requested_vnd > 0),
  reason text NOT NULL,
  status text NOT NULL CHECK (status IN ('submitted','approved','rejected')),
  idempotency_key text NOT NULL UNIQUE,
  updated_at timestamptz NOT NULL
);
CREATE INDEX ON erp.orders(account_id);
CREATE INDEX ON erp.credit_requests(account_id);

-- Bảng phục vụ do bước publish ghi (đọc từ Gold)
CREATE TABLE serving.account_features (
  account_id text PRIMARY KEY,
  display_name text, region text, segment text, status text,
  credit_vnd bigint,
  confirmed_orders int NOT NULL DEFAULT 0,
  confirmed_total_vnd bigint NOT NULL DEFAULT 0,
  open_requests int NOT NULL DEFAULT 0,
  gold_version bigint NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now()
);

-- Debezium cần REPLICA IDENTITY FULL để delete mang đủ dữ liệu
ALTER TABLE crm.accounts REPLICA IDENTITY FULL;
ALTER TABLE erp.orders REPLICA IDENTITY FULL;
ALTER TABLE erp.credit_requests REPLICA IDENTITY FULL;
CREATE PUBLICATION day28_publication FOR TABLE crm.accounts, erp.orders, erp.credit_requests;

-- Quyền tối thiểu
GRANT USAGE ON SCHEMA crm, erp TO cdc, agent_app;
GRANT SELECT ON ALL TABLES IN SCHEMA crm, erp TO cdc, agent_app;
GRANT INSERT ON erp.credit_requests TO agent_app;
GRANT USAGE ON SCHEMA serving TO ingest, agent_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON serving.account_features TO ingest;
GRANT SELECT ON serving.account_features TO agent_app;

-- Heartbeat cho Debezium: connector tự ghi bảng này mỗi vài giây khi đang stream khỏe.
-- `ts` cũ quá ngưỡng trong khi slot vẫn active = connector kẹt (vd. sau khi Kafka tắt, walsender cũ giữ slot);
-- watchdog trong dịch vụ pipeline sẽ giải phóng slot. Bảng KHÔNG nằm trong publication.
CREATE SCHEMA ops;
CREATE TABLE ops.heartbeat (id int PRIMARY KEY, ts timestamptz NOT NULL);
INSERT INTO ops.heartbeat VALUES (1, now());
GRANT USAGE ON SCHEMA ops TO cdc, ingest;
GRANT SELECT, INSERT, UPDATE ON ops.heartbeat TO cdc;
GRANT SELECT ON ops.heartbeat TO ingest;
GRANT pg_signal_backend TO ingest;   -- chỉ để watchdog kết thúc walsender bị treo (không áp dụng cho superuser)
