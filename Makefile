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
check: lint test render ## Lint, test, and verify templates render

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

.PHONY: clean
clean: ## Remove rendered output
	rm -rf $(BUILD)
