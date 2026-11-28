# CivicGraph developer commands. `make help` lists them.
UV ?= uv
# Podman users: export DOCKER_HOST to the Podman socket, or `make up COMPOSE="podman compose"`.
COMPOSE ?= docker compose

.DEFAULT_GOAL := help
PG_TEST_URL := postgresql+psycopg://civic_test:test-only-password@127.0.0.1:55433/civicgraph_test
NEO4J_TEST_URI := bolt://127.0.0.1:57687

.PHONY: help install lint format typecheck test test-integration check-secrets check secrets up down demo-ingest \
	demo-graph

help:  ## List targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-20s %s\n", $$1, $$2}'

install:  ## Create .venv with runtime and dev dependencies
	$(UV) sync

lint:  ## Ruff lint + format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format:  ## Apply ruff formatting and safe fixes
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck:  ## mypy --strict on src/civicgraph
	$(UV) run mypy

test:  ## Unit tests (no external services)
	$(UV) run pytest -m "not integration and not evaluation"

test-integration:  ## Integration tests against disposable PostgreSQL + Neo4j (compose profile "test")
	$(COMPOSE) --profile test up -d --wait postgres-test neo4j-test
	PYTEST_POSTGRES_URL=$(PG_TEST_URL) PYTEST_NEO4J_URI=$(NEO4J_TEST_URI) PYTEST_NEO4J_PASSWORD=test-only-password \
	  $(UV) run pytest -m integration; \
	  status=$$?; $(COMPOSE) --profile test rm -sf postgres-test neo4j-test; exit $$status

secrets:  ## Create local secrets once in deploy/secrets (never committed)
	@mkdir -p deploy/secrets && chmod 700 deploy/secrets
	@for name in postgres_password pii_hmac_key neo4j_password; do \
	  test -f deploy/secrets/$$name || python3 -c "import secrets; print(secrets.token_urlsafe(32), end='')" > deploy/secrets/$$name; \
	done
	@printf 'neo4j/%s' "$$(cat deploy/secrets/neo4j_password)" > deploy/secrets/neo4j_auth
	@echo "secrets ready in deploy/secrets/"

up: secrets  ## Start the local stack (PostgreSQL, Neo4j; more services in later steps)
	$(COMPOSE) up -d --wait

down:  ## Stop the stack (keeps volumes)
	$(COMPOSE) down

demo-ingest:  ## Ingest every synthetic source into the local SQLite catalog (no services needed)
	$(UV) run civicgraph ingest run

demo-graph:  ## Resolve entities and print the in-memory graph summary (no services needed)
	$(UV) run civicgraph er run > /dev/null
	$(UV) run civicgraph graph build --dry-run

check-secrets:  ## Fail on credentials or unmasked CPFs in the working tree
	$(UV) run python scripts/check_no_secrets.py

check: lint typecheck test check-secrets  ## Everything CI runs before integration tests
