# CivicGraph developer commands. `make help` lists them.
UV ?= uv
# Podman users: export DOCKER_HOST to the Podman socket, or `make up COMPOSE="podman compose"`.
COMPOSE ?= docker compose

.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test check-secrets check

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

check-secrets:  ## Fail on credentials or unmasked CPFs in the working tree
	$(UV) run python scripts/check_no_secrets.py

check: lint typecheck test check-secrets  ## Everything CI runs before integration tests
