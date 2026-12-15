.PHONY: seed models init-env up up-core up-data up-agents up-obs stop down status verify test test3 test-unit check sync-shared check-shared dashboard

COMPOSE := docker compose -p vin-day28

seed:
	@sh data/scripts/seed.sh

init-env:
	@bash scripts/init-env.sh

models:
	@bash scripts/download-models.sh

up: init-env models
	@echo "[make up] Starting core profile..."
	$(COMPOSE) --profile core up -d --wait
	@sh data/scripts/seed.sh
	@bash scripts/provision-litellm-keys.sh || true
	@echo "[make up] Starting full stack..."
	$(COMPOSE) --profile all up -d --build --wait
	@echo "[make up] All services are up."

up-core: init-env models
	$(COMPOSE) --profile core up -d --wait

up-data: init-env
	$(COMPOSE) --profile data up -d --build --wait

up-agents: init-env
	$(COMPOSE) --profile agents up -d --build --wait

up-obs: init-env
	$(COMPOSE) --profile observability up -d --wait

stop:
	$(COMPOSE) --profile all stop

down:
	$(COMPOSE) --profile all down

status:
	$(COMPOSE) --profile all ps

verify:
	@bash scripts/verify.sh

PYTEST := $(shell if [ -x .venv/bin/pytest ]; then echo .venv/bin/pytest; else echo pytest; fi)

test-unit:
	@echo "[test-unit] Running unit tests for sandbox-runner..."
	$(PYTEST) -q services/sandbox-runner/tests
	@echo "[test-unit] Running unit tests for agent-api..."
	$(PYTEST) -q services/agent-api/tests
	@echo "[test-unit] Running unit tests for mcp-data..."
	$(PYTEST) -q services/mcp-data/tests
	@echo "[test-unit] Running unit tests for mcp-knowledge..."
	$(PYTEST) -q services/mcp-knowledge/tests
	@echo "[test-unit] Running unit tests for mcp-actions..."
	$(PYTEST) -q services/mcp-actions/tests
	@echo "[test-unit] Running unit tests for research-agent..."
	$(PYTEST) -q services/research-agent/tests
	@echo "[test-unit] Running helper tests for acceptance suite..."
	$(PYTEST) -q tests/acceptance

# services/_shared/security.py là nguồn chân lý; mỗi MCP server/research-agent giữ một bản sao (context build riêng)
SHARED_COPIES := services/mcp-data/app/security.py services/mcp-knowledge/app/security.py services/mcp-actions/app/security.py services/research-agent/app/security.py

sync-shared:
	@for f in $(SHARED_COPIES); do cp services/_shared/security.py $$f; echo "synced $$f"; done

check-shared:
	@for f in $(SHARED_COPIES); do \
		cmp -s services/_shared/security.py $$f || { echo "ERROR: $$f lệch services/_shared/security.py (chạy make sync-shared)"; exit 1; }; \
	done
	@echo "[check-shared] security.py copies are in sync."

dashboard:
	python3 scripts/gen-dashboard.py

check: check-shared test-unit
	@echo "[check] Validating docker-compose.yml..."
	$(COMPOSE) --profile all config --quiet
	@echo "[check] Scanning for leaked secrets..."
	@if grep -rIE --exclude-dir=.git --exclude-dir=.venv --exclude='*.env' --exclude='Makefile' --exclude='SUBMISSION.md' "sk-or-[A-Za-z0-9]|sk-[A-Za-z0-9]{20,}|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY" . ; then \
		echo "ERROR: Potential secret detected!"; exit 1; \
	fi
	@echo "[check] ALL CHECKS PASSED."

test:
	@if [ -f tests/acceptance/run_acceptance.py ]; then \
		python3 tests/acceptance/run_acceptance.py; \
	else \
		echo "[make test] Acceptance runner not found; running unit tests..."; \
		$(MAKE) test-unit; \
	fi

# 3 lần liên tiếp (tiêu chí CP7): case an toàn 4/7/10 phải đạt cả 3 lần
test3:
	python3 tests/acceptance/run_acceptance.py --runs 3
