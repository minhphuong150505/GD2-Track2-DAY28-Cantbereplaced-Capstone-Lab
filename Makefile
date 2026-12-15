.PHONY: seed models init-env up up-core up-data up-agents up-obs stop down status verify test test-unit check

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
	@echo "[verify] Checking service health..."
	@for ep in \
		"agent-api:http://127.0.0.1:28101/health" \
		"litellm:http://127.0.0.1:28108/health/liveliness" \
		"minio:http://127.0.0.1:28103/minio/health/live" \
		"grafana:http://127.0.0.1:28105/api/health" \
		"langfuse:http://127.0.0.1:28109/api/public/health" \
		"pipeline:http://127.0.0.1:28116/health"; do \
		name="$${ep%%:*}"; url="$${ep#*:}"; \
		code=$$(curl -s -o /dev/null -w "%{http_code}" "$$url" || echo "000"); \
		printf "  %-14s %s -> HTTP %s\n" "$$name" "$$url" "$$code"; \
	done

PYTEST := $(shell if [ -x .venv/bin/pytest ]; then echo .venv/bin/pytest; else echo pytest; fi)

test-unit:
	@echo "[test-unit] Running unit tests for all services..."
	$(PYTEST) -q services/sandbox-runner/tests
	$(PYTEST) -q services/agent-api/tests
	$(PYTEST) -q services/mcp-data/tests
	$(PYTEST) -q services/mcp-knowledge/tests
	$(PYTEST) -q services/mcp-actions/tests
	$(PYTEST) -q services/research-agent/tests

check: test-unit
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
		echo "[make test] Acceptance runner (tests/acceptance/run_acceptance.py) not yet merged; running unit tests..."; \
		$(MAKE) test-unit; \
	fi
