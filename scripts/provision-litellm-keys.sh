#!/usr/bin/env bash
set -euo pipefail

if [[ ! -f .env ]]; then
  echo "[litellm-keys] .env not found; run scripts/init-env.sh first." >&2
  exit 1
fi

set -a
source .env
set +a

LITELLM_URL="${LITELLM_URL:-http://127.0.0.1:28108}"

provision_key() {
  local alias="$1"
  local key="$2"
  local budget="$3"

  local code
  code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
    "${LITELLM_URL}/key/info?key=${key}")

  if [[ "$code" == "200" ]]; then
    echo "[litellm-keys] Virtual key for ${alias} already exists."
    return 0
  fi

  curl -sf -X POST "${LITELLM_URL}/key/generate" \
    -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
    -H "Content-Type: application/json" \
    -d "{
      \"key\": \"${key}\",
      \"key_alias\": \"${alias}\",
      \"max_budget\": ${budget},
      \"models\": [\"llm\", \"embed\"]
    }" >/dev/null
  echo "[litellm-keys] Provisioned virtual key for ${alias} (budget: \$${budget})."
}

provision_key "agent-api" "${AGENT_LITELLM_KEY}" "1.0"
provision_key "research-agent" "${RESEARCH_LITELLM_KEY}" "0.5"
