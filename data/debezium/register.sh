#!/bin/sh
# Đăng ký connector (idempotent: PUT config). Dùng cho service register-cdc.
set -eu
CONNECT_URL="${CONNECT_URL:-http://connect:8083}"
PASS="$(cat "${CDC_PASSWORD_FILE:-/secrets/cdc_password}")"
until curl -sf "$CONNECT_URL/connectors" >/dev/null; do sleep 2; done
python3 - "$PASS" <<'PY' > /tmp/cfg.json
import json,sys
c=json.load(open('/connector.json'))['config']
c['database.password']=sys.argv[1]
print(json.dumps(c))
PY
curl -sf -X PUT -H 'Content-Type: application/json' --data @/tmp/cfg.json "$CONNECT_URL/connectors/capstone-cdc/config"
echo
