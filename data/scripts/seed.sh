#!/bin/sh
# Sinh dữ liệu (nếu chưa có) rồi nạp vào Postgres nếu bảng còn rỗng. Chạy từ gốc repo. Idempotent.
set -eu
SEED="${SEED:-28}"
[ -f data/generated/seed.sql ] || python3 data/generator/generate.py --seed "$SEED" --out data/generated
N=$(docker compose -p "${COMPOSE_PROJECT_NAME:-vin-day28}" exec -T postgres psql -U postgres -d capstone -Atc "select count(*) from crm.accounts")
if [ "$N" = "0" ]; then
  docker compose -p "${COMPOSE_PROJECT_NAME:-vin-day28}" exec -T postgres psql -U postgres -d capstone -v ON_ERROR_STOP=1 -q < data/generated/seed.sql
  echo "đã nạp seed"
else
  echo "đã có $N khách, bỏ qua"
fi
