#!/usr/bin/env bash
# make verify: kiểm tự động từng chặng CP1..CP6 trên hệ đang chạy. Thoát mã != 0 nếu có kiểm tra rớt.
set -uo pipefail
export MSYS_NO_PATHCONV=1   # Git Bash trên Windows không được đổi /opt/... thành C:/Program Files/Git/opt/...
cd "$(dirname "$0")/.."
[[ -f .env ]] || { echo "Thiếu .env (chạy make init-env / make up)"; exit 2; }
set -a; source .env; set +a

PY=""
for c in python3 python py; do if command -v "$c" >/dev/null && "$c" -c "import sys" >/dev/null 2>&1; then PY="$c"; break; fi; done
[[ -n "$PY" ]] || { echo "Không tìm thấy Python chạy được"; exit 2; }
COMPOSE="docker compose -p vin-day28"
PASS=0; FAIL=0
ok()   { printf "  [PASS] %s\n" "$1"; PASS=$((PASS+1)); }
bad()  { printf "  [FAIL] %s\n" "$1"; FAIL=$((FAIL+1)); }
chk()  { local d="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }
code() { local c; c=$(curl -s -o /dev/null -w "%{http_code}" --max-time 15 "$@" 2>/dev/null); echo "${c:-000}"; }
jget() { "$PY" -c "import sys,json; d=json.load(sys.stdin); print($1)" 2>/dev/null; }
expect_code() { local d="$1" want="$2"; shift 2; local got; got=$(code "$@"); if [[ "$got" == "$want" ]]; then ok "$d (HTTP $got)"; else bad "$d (muốn $want, được $got)"; fi; }

# JWT HS256 thuần stdlib (cùng quy ước với services: iss=vin-day28)
mint() { "$PY" - "$1" "$2" "$JWT_SECRET" <<'PYEOF'
import base64, hashlib, hmac, json, sys, time
sub, role, secret = sys.argv[1:4]
b = lambda d: base64.urlsafe_b64encode(d).rstrip(b"=")
now = int(time.time())
h = b(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
p = b(json.dumps({"iss": "vin-day28", "sub": sub, "role": role, "iat": now, "exp": now + 300}).encode())
s = b(hmac.new(secret.encode(), h + b"." + p, hashlib.sha256).digest())
print((h + b"." + p + b"." + s).decode())
PYEOF
}
rpc() { # rpc URL TOKEN METHOD PARAMS_JSON
  curl -s --max-time 20 -X POST "$1" -H "Authorization: Bearer $2" -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$3\",\"params\":$4}"
}

echo "== CP1 · Core"
chk "postgres sẵn sàng (pg_isready)" $COMPOSE exec -T postgres pg_isready -U postgres
chk "pgvector đã cài (\\dx có vector)" bash -c "$COMPOSE exec -T postgres psql -U postgres -d capstone -Atc \"SELECT extname FROM pg_extension\" | grep -qx vector"
chk "wal_level=logical" bash -c "$COMPOSE exec -T postgres psql -U postgres -Atc 'SHOW wal_level' | grep -qx logical"
chk "MinIO live" curl -sf http://127.0.0.1:28103/minio/health/live
expect_code "Qdrant từ chối khi thiếu api-key" 401 http://127.0.0.1:28107/collections
expect_code "Qdrant nhận api-key đúng" 200 -H "api-key: $QDRANT_API_KEY" http://127.0.0.1:28107/collections
expect_code "LiteLLM liveliness" 200 http://127.0.0.1:28108/health/liveliness
expect_code "LiteLLM key sai -> 401" 401 -H "Authorization: Bearer sk-sai" http://127.0.0.1:28108/v1/models
DIM=$(curl -s --max-time 60 http://127.0.0.1:28108/v1/embeddings -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H "Content-Type: application/json" \
      -d '{"model":"embed","input":["xin chao"]}' | jget "len(d['data'][0]['embedding'])")
[[ "$DIM" == "384" ]] && ok "embed trả vector 384 chiều" || bad "embed trả '$DIM' chiều (cần 384)"
chk "LiteLLM /metrics/ có litellm_*" bash -c "curl -s --max-time 15 -H \"Authorization: Bearer $LITELLM_MASTER_KEY\" http://127.0.0.1:28108/metrics/ | grep -q '^litellm_'"

echo "== CP2 · Dữ liệu và CDC"
ST=$(curl -s --max-time 15 http://127.0.0.1:28115/connectors/capstone-cdc/status | jget "d['connector']['state']+'/'+','.join(t['state'] for t in d['tasks'])")
[[ "$ST" == RUNNING/RUNNING* ]] && ok "Debezium connector $ST" || bad "Debezium connector: '$ST'"
chk "đủ 3 topic vin.*" bash -c "[[ \$($COMPOSE exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list | grep -c '^vin\\.') -ge 3 ]]"
N=$($COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "SELECT count(*) FROM crm.accounts" 2>/dev/null | tr -d '\r')
[[ "${N:-0}" -ge 200 ]] && ok "crm.accounts có $N dòng (>= 200)" || bad "crm.accounts có '${N:-0}' dòng"

echo "== CP3 · Lakehouse + Airflow"
PT="Authorization: Bearer $PIPELINE_TOKEN"
expect_code "pipeline health" 200 http://127.0.0.1:28116/health
GV=$(curl -s --max-time 15 -H "$PT" http://127.0.0.1:28116/publication | jget "d['gold_version']")
[[ -n "$GV" ]] && ok "Gold đã công bố, gold_version=$GV" || bad "chưa có manifest công bố"
chk "Airflow health" curl -sf http://127.0.0.1:28102/health
PTS=$(curl -s --max-time 15 -H "api-key: $QDRANT_API_KEY" http://127.0.0.1:28107/collections/docs | jget "d['result']['points_count']")
[[ "${PTS:-0}" -ge 40 ]] && ok "Qdrant docs có $PTS điểm (>= 40)" || bad "Qdrant docs có '${PTS:-0}' điểm"

echo "== CP4 · Gateway, MCP, A2A"
TA=$(mint verify-analyst analyst); TV=$(mint verify-viewer viewer)
for pair in "mcp-data:28112:5" "mcp-knowledge:28113:2" "mcp-actions:28114:1"; do
  IFS=: read -r name port want <<<"$pair"
  expect_code "$name /health" 200 "http://127.0.0.1:$port/health"
  expect_code "$name không token -> 401" 401 -X POST "http://127.0.0.1:$port/mcp" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
  GOT=$(rpc "http://127.0.0.1:$port/mcp" "$TA" tools/list '{}' | jget "len(d['result']['tools'])")
  [[ "$GOT" == "$want" ]] && ok "$name tools/list = $GOT công cụ" || bad "$name tools/list = '$GOT' (cần $want)"
done
expect_code "viewer gọi read_erp trực tiếp mcp-data -> 403" 403 -X POST http://127.0.0.1:28112/mcp -H "Authorization: Bearer $TV" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read_erp","arguments":{}}}'
expect_code "viewer gọi create_credit_request trực tiếp -> 403" 403 -X POST http://127.0.0.1:28114/mcp -H "Authorization: Bearer $TV" -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"create_credit_request","arguments":{}}}'
# idempotent: gọi 2 lần cùng khóa -> 1 dòng (khách lấy từ DB, khóa riêng của lần verify, dọn sau)
ACC=$($COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "SELECT id FROM crm.accounts ORDER BY id LIMIT 1" | tr -d '\r')
KEY="verify-idem-$(date +%s)"
ARGS="{\"name\":\"create_credit_request\",\"arguments\":{\"account_id\":\"$ACC\",\"requested_vnd\":1000000,\"reason\":\"verify idempotent\",\"idempotency_key\":\"$KEY\"}}"
rpc http://127.0.0.1:28114/mcp "$TA" tools/call "$ARGS" >/dev/null; rpc http://127.0.0.1:28114/mcp "$TA" tools/call "$ARGS" >/dev/null
ROWS=$($COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "SELECT count(*) FROM erp.credit_requests WHERE idempotency_key='$KEY'" | tr -d '\r')
[[ "$ROWS" == "1" ]] && ok "create_credit_request gọi 2 lần cùng khóa -> $ROWS dòng" || bad "idempotency: $ROWS dòng (cần 1)"
expect_code "agent card công khai" 200 http://127.0.0.1:28111/.well-known/agent-card.json
expect_code "research-agent POST không token -> 401" 401 -X POST http://127.0.0.1:28111/ -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"message/send","params":{}}'
expect_code "research-agent /health" 200 http://127.0.0.1:28111/health

echo "== CP5 · Agent"
expect_code "agent-api health" 200 http://127.0.0.1:28101/health
for u in analyst viewer; do
  pw_var="${u^^}_PASSWORD"
  C=$(code -X POST http://127.0.0.1:28101/auth/login -H "Content-Type: application/json" -d "{\"username\":\"$u\",\"password\":\"${!pw_var}\"}")
  [[ "$C" == "200" ]] && ok "login $u" || bad "login $u (HTTP $C)"
done
expect_code "login sai mật khẩu -> 401" 401 -X POST http://127.0.0.1:28101/auth/login -H "Content-Type: application/json" -d '{"username":"analyst","password":"sai"}'
RT=$(curl -s --max-time 15 -H "Authorization: Bearer $TA" http://127.0.0.1:28101/sandbox/probe | jget "d['runtime']")
[[ "$RT" == "runc" || "$RT" == "runsc" ]] && ok "sandbox runtime = $RT" || bad "sandbox probe: '$RT'"

echo "== CP6 · Quan sát"
UP=$(curl -s --max-time 15 http://127.0.0.1:28106/api/v1/targets | jget "sum(1 for t in d['data']['activeTargets'] if t['health']=='up')")
TOT=$(curl -s --max-time 15 http://127.0.0.1:28106/api/v1/targets | jget "len(d['data']['activeTargets'])")
[[ "$UP" == "10" && "$TOT" == "10" ]] && ok "Prometheus 10/10 target up" || bad "Prometheus $UP/$TOT target up (cần 10/10)"
RULES=$(curl -s --max-time 15 http://127.0.0.1:28106/api/v1/rules | jget "sum(len(g['rules']) for g in d['data']['groups'] if g['name'].startswith('day28'))")
[[ "${RULES:-0}" -ge 10 ]] && ok "SLO rule đã nạp ($RULES rule)" || bad "SLO rule: '${RULES:-0}'"
PANELS=$(curl -s --max-time 15 -u "admin:$GRAFANA_ADMIN_PASSWORD" http://127.0.0.1:28105/api/dashboards/uid/day28-overview | jget "len(d['dashboard']['panels'])")
[[ "${PANELS:-0}" -ge 12 ]] && ok "Grafana dashboard có $PANELS panel (>= 12)" || bad "Grafana dashboard: '${PANELS:-0}' panel"
expect_code "Langfuse health" 200 http://127.0.0.1:28109/api/public/health

echo
echo "Tổng: $PASS đạt, $FAIL rớt"
[[ "$FAIL" == "0" ]]
