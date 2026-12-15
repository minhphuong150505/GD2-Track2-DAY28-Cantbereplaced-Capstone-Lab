#!/bin/bash
# Chạy 1 lần khi volume rỗng. Mật khẩu lấy từ biến môi trường của container postgres.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE cdc LOGIN REPLICATION PASSWORD '${CDC_PASSWORD}';
CREATE ROLE ingest LOGIN PASSWORD '${INGEST_DB_PASSWORD}';
CREATE ROLE agent_app LOGIN PASSWORD '${APP_DB_PASSWORD}';
CREATE ROLE airflow LOGIN PASSWORD '${AIRFLOW_DB_PASSWORD}';
CREATE ROLE litellm LOGIN PASSWORD '${LITELLM_DB_PASSWORD}';
CREATE ROLE langfuse LOGIN PASSWORD '${LANGFUSE_DB_PASSWORD}';
CREATE ROLE agent_state LOGIN PASSWORD '${AGENT_DB_PASSWORD}';
SELECT 'CREATE DATABASE capstone' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='capstone')\\gexec
CREATE DATABASE airflow OWNER airflow;
CREATE DATABASE litellm OWNER litellm;
CREATE DATABASE langfuse OWNER langfuse;
CREATE DATABASE agent OWNER agent_state;
SQL
