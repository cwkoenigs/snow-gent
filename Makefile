.DEFAULT_GOAL := help
SHELL := /bin/bash

CONN  ?= default
VARS  ?= deployment.yml
BUILD ?= build

# Pull a value out of deployment.yml. Recursive (=) not immediate (:=), so the
# subprocess only runs for targets that actually need it.
var = $(shell uv run python -c "from pathlib import Path; from snow_gent.render import load_vars; print(load_vars(Path('$(VARS)'))['$(1)'])")

IMAGE    = $(call var,project.name)
TAG      = $(call var,project.image_tag)
REGISTRY = $(call var,service.registry_url)
SERVICE  = $(call var,agent.fqn).$(call var,service.name)

CONSOLE_IMAGE   = $(call var,console.image_name)
CONSOLE_SERVICE = $(call var,agent.fqn).$(call var,console.service_name)

.PHONY: help
help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "  All Snowflake identifiers come from $(VARS). Edit that, then 'make render'."

.PHONY: install
install: ## Create the local venv and install dev deps
	uv venv && uv pip install -e ".[dev]"

.PHONY: render
render: ## Render deployment.yml -> build/ (SQL, service spec, agent env)
	uv run snow-gent render --vars $(VARS) --out $(BUILD)

.PHONY: lint
lint: ## Lint
	uv run ruff check src tests

.PHONY: test
test: ## Run unit tests (no Snowflake connection required)
	uv run pytest -q

.PHONY: check
check: lint test render ## Lint, test, and verify templates render (the agent and the shared core)

.PHONY: check-all
check-all: check advisor-check monitor-check console-check ## Every piece's checks, in one go

.PHONY: sql
sql: render ## Apply all rendered DDL in order (build/sql/0*.sql)
	@for f in $(BUILD)/sql/0*.sql; do \
		echo "==> $$f"; \
		snow sql -c $(CONN) -f "$$f" || exit 1; \
	done

.PHONY: run-once
run-once: render ## Run a single monitoring cycle locally
	uv run snow-gent run-once

.PHONY: reflect
reflect: render ## Run the learning pass (distil lessons from episodes + feedback)
	uv run snow-gent reflect

.PHONY: doctor
doctor: render ## Verify connectivity, grants, Cortex, and the notification integration
	uv run snow-gent doctor

.PHONY: build
build: ## Build the container image (linux/amd64 for SPCS)
	docker build --platform linux/amd64 -t $(IMAGE):$(TAG) .

.PHONY: push
push: ## Tag and push to the Snowflake image repository (target from deployment.yml)
	docker tag $(IMAGE):$(TAG) $(REGISTRY)/$(IMAGE):$(TAG)
	docker push $(REGISTRY)/$(IMAGE):$(TAG)

.PHONY: deploy
deploy: render ## Create the SPCS service
	snow sql -c $(CONN) -f $(BUILD)/sql/06_service.sql

.PHONY: logs
logs: ## Tail the SPCS service logs
	snow sql -c $(CONN) -q "SELECT SYSTEM\$$GET_SERVICE_LOGS('$(SERVICE)', 0, 'agent', 200);"

.PHONY: status
status: ## Show service status
	snow sql -c $(CONN) -q "SELECT SYSTEM\$$GET_SERVICE_STATUS('$(SERVICE)');"

# --- operations console -----------------------------------------------------
# A separate app under console/ with its own dependencies. The agent image is
# deliberately not involved: it ships with the connector and PyYAML, and a web
# framework plus a node build has no business in it.

.PHONY: console-install
console-install: ## Install the console (API deps + frontend deps)
	cd console/api && uv sync --extra dev
	cd console/web && npm install

.PHONY: console-api
console-api: ## Serve the console API on :8787 (reads the same .env as the agent)
	cd console/api && uv run snow-gent-console --reload

.PHONY: console-web
console-web: ## Serve the console frontend on :5173, proxying /api to :8787
	cd console/web && npm run dev

.PHONY: console-demo
console-demo: console-build ## Serve the console on :8787 from synthetic data (no connection)
	cd console/api && uv run snow-gent-console --demo

.PHONY: console-build
console-build: ## Build the frontend so the API can serve it on its own
	cd console/web && npm run build

.PHONY: console-check
console-check: ## Lint + test the console API and typecheck the frontend
	cd console/api && uv run ruff check . && uv run pytest -q
	cd console/web && npm run typecheck

.PHONY: console-image
console-image: ## Build the console image (linux/amd64 for SPCS)
	docker build --platform linux/amd64 -f console/Dockerfile -t $(CONSOLE_IMAGE):$(TAG) .

.PHONY: console-push
console-push: ## Tag and push the console image to the Snowflake image repository
	docker tag $(CONSOLE_IMAGE):$(TAG) $(REGISTRY)/$(CONSOLE_IMAGE):$(TAG)
	docker push $(REGISTRY)/$(CONSOLE_IMAGE):$(TAG)

.PHONY: console-service
console-service: render ## Create the console SPCS service
	snow sql -c $(CONN) -f $(BUILD)/sql/07_console_service.sql

.PHONY: console-url
console-url: ## Show the console's public endpoint
	snow sql -c $(CONN) -q "SHOW ENDPOINTS IN SERVICE $(CONSOLE_SERVICE);"

.PHONY: console-status
console-status: ## Show the console service status
	snow sql -c $(CONN) -q "SELECT SYSTEM\$$GET_SERVICE_STATUS('$(CONSOLE_SERVICE)');"

.PHONY: console-service-logs
console-service-logs: ## Tail the console service logs
	snow sql -c $(CONN) -q "SELECT SYSTEM\$$GET_SERVICE_LOGS('$(CONSOLE_SERVICE)', 0, 'console', 200);"

# --- advisor ----------------------------------------------------------------
# Learns how each tagged job responds to warehouse size and logs
# recommendations. A separate piece: its own config (advisor/advisor.yml), its
# own schema, its own command. Nothing in the agent imports it. No target here
# needs a connection except advisor-sql and advise.

.PHONY: advisor-render
advisor-render: ## Render advisor/advisor.yml -> advisor/build/ (SQL + advisor.env)
	uv run snow-advisor render

.PHONY: advisor-check
advisor-check: ## Lint + test the advisor (no connection needed)
	uv run ruff check advisor
	uv run pytest -q advisor/tests

.PHONY: advisor-sql
advisor-sql: advisor-render ## Create the advisor's schema, tables and views
	@for f in advisor/build/sql/*.sql; do \
		echo "==> $$f"; \
		snow sql -c $(CONN) -f "$$f" || exit 1; \
	done

.PHONY: advise
advise: advisor-render ## Learn job sizing from query history and log recommendations (changes nothing)
	uv run snow-advisor run

.PHONY: advise-simulate
advise-simulate: ## Check the sizing learner against a synthetic fleet (no connection needed)
	uv run snow-advisor simulate

# --- infra_monitor v2 --------------------------------------------------------
# A Snowsight dashboard over self-adapting views, rendered from
# infra_monitor/v2/monitor.yml. Separate from the agent: nothing in src/ imports
# it and it is not in either image. No target here needs a connection except
# monitor-sql and monitor-status.

MONITOR     := infra_monitor/v2
MONITOR_FQN = $(shell cd $(MONITOR) && uv run python -c "from imon.build import Paths; from imon.config import load; print(load(Paths.default().config).values['monitor.fqn'])")

.PHONY: monitor-render
monitor-render: ## Render infra_monitor/v2/monitor.yml + catalog -> infra_monitor/v2/build/
	cd $(MONITOR) && uv run python -m imon render

.PHONY: monitor-verify
monitor-verify: ## Render, check the output, and print what the monitor will build
	cd $(MONITOR) && uv run python -m imon verify

.PHONY: monitor-check
monitor-check: ## Lint + test infra_monitor v2 (no connection needed)
	uv run ruff check $(MONITOR)
	uv run pytest -q $(MONITOR)/tests

.PHONY: monitor-sql
monitor-sql: monitor-verify ## Apply the monitor's SQL in order, as the connection's role
	@for f in $(MONITOR)/build/sql/*.sql; do \
		echo "==> $$f"; \
		snow sql -c $(CONN) -f "$$f" || exit 1; \
	done

.PHONY: monitor-preview
monitor-preview: ## Snapshot the live monitor views into infra_monitor/v2/build/preview.html and open it
	cd $(MONITOR) && uv run python -m imon preview -c $(CONN) --open

.PHONY: monitor-status
monitor-status: ## Show each monitor view's source, window, and the grant that would upgrade it
	snow sql -c $(CONN) -q "SELECT VIEW_NAME, SOURCE_USED, WINDOW_DAYS, IS_DEGRADED, TO_UPGRADE FROM $(MONITOR_FQN).V_BUILD_STATUS ORDER BY IS_DEGRADED DESC, VIEW_NAME;"

# --- Snowflake App Runtime (blocked upstream; see console/README.md) --------

.PHONY: console-deploy
console-deploy: render ## (blocked) Deploy via snow app deploy — App Runtime
	snow app deploy -c $(CONN)

.PHONY: clean
clean: ## Remove rendered output
	rm -rf $(BUILD)
