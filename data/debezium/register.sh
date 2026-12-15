#!/bin/sh
# Đăng ký connector (idempotent: PUT config). Không cần python/jq: thay placeholder bằng sed.
set -eu
CONNECT_URL="${CONNECT_URL:-http://connect:8083}"
PASS="$(cat "${CDC_PASSWORD_FILE:-/secrets/cdc_password}")"
until curl -sf "$CONNECT_URL/connectors" >/dev/null; do sleep 2; done
sed "s|__CDC_PASSWORD__|$PASS|" /connector.json > /tmp/cfg.json
curl -sf -X PUT -H 'Content-Type: application/json' --data @/tmp/cfg.json "$CONNECT_URL/connectors/capstone-cdc/config" >/dev/null
echo "connector capstone-cdc đã đăng ký"
