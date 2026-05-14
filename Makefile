SHELL := /bin/bash
.DEFAULT_GOAL := help

# ============================================================
# LangLedger v2 — Makefile
# ============================================================

.PHONY: help setup install install-sdk install-dashboard install-portal \
        up down logs restart \
        migrate migrate-create seed \
        test-unit test-integration test-e2e test-anchor test test-all \
        lint fmt clean nuke \
        anchor-fabric-up anchor-fabric-down anchor-fabric-deploy \
        anchor-hedera-test anchor-ethl2-test \
        sdk-build sdk-publish-test sdk-publish \
        portal-dev portal-build dashboard-dev dashboard-build \
        smoke tamper-demo verify-event

## ----------------------------------------------------------------
## Help
## ----------------------------------------------------------------

help: ## Show this help
	@echo ""
	@echo "LangLedger v2 — available targets:"
	@echo ""
	@awk 'BEGIN {FS = ":.*?## "}; /^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-25s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo ""

## ----------------------------------------------------------------
## Setup
## ----------------------------------------------------------------

setup: ## One-shot bootstrap (Python + SDK + portal + dashboard + .env)
	@echo ">> Bootstrapping LangLedger v2..."
	@if [ ! -f .env ]; then cp .env.example .env && echo ">> Created .env from .env.example"; else echo ">> .env already exists"; fi
	@$(MAKE) install
	@$(MAKE) install-sdk
	@$(MAKE) install-portal
	@$(MAKE) install-dashboard
	@echo ">> Setup complete."

install: ## Install Python deps via uv
	uv sync

install-sdk: ## Install Python SDK deps
	cd sdk/python && uv sync

install-dashboard: ## Install dashboard deps (pnpm)
	cd dashboard && pnpm install

install-portal: ## Install auditor portal deps (pnpm)
	cd auditor-portal && pnpm install

## ----------------------------------------------------------------
## Services (Docker)
## ----------------------------------------------------------------

up: ## Start full stack (services + dashboard + portal)
	docker compose up -d

down: ## Stop full stack
	docker compose down

logs: ## Tail logs for all services
	docker compose logs -f

restart: ## Restart full stack
	$(MAKE) down
	$(MAKE) up

## ----------------------------------------------------------------
## Database
## ----------------------------------------------------------------

migrate: ## Apply Alembic migrations
	alembic upgrade head

migrate-create: ## Create new migration: make migrate-create NAME="msg"
	alembic revision --autogenerate -m "$(NAME)"

seed: ## Seed dev data
	python scripts/seed.py

## ----------------------------------------------------------------
## Testing
## ----------------------------------------------------------------

test-unit: ## Run unit tests
	pytest tests/unit services/ingester/tests/unit

test-integration: ## Run integration tests
	pytest tests/integration

test-e2e: ## Run end-to-end tests
	pytest tests/e2e

test-anchor: ## Run tests for currently selected anchor backend
	pytest tests/anchors

test: ## Run unit + integration
	$(MAKE) test-unit
	$(MAKE) test-integration

test-all: ## Run all test suites
	$(MAKE) test-unit
	$(MAKE) test-integration
	$(MAKE) test-e2e
	$(MAKE) test-anchor

## ----------------------------------------------------------------
## Lint / Format
## ----------------------------------------------------------------

lint: ## Lint (ruff + black --check + mypy)
	ruff check .
	black --check .
	mypy .

fmt: ## Auto-format (ruff --fix + black)
	ruff check --fix .
	black .

## ----------------------------------------------------------------
## Clean
## ----------------------------------------------------------------

clean: ## Remove caches and build artifacts
	find . -type d -name "__pycache__" -prune -exec rm -rf {} +
	find . -type d -name ".pytest_cache" -prune -exec rm -rf {} +
	find . -type d -name ".mypy_cache" -prune -exec rm -rf {} +
	find . -type d -name ".ruff_cache" -prune -exec rm -rf {} +
	find . -type d -name "node_modules" -prune -exec rm -rf {} +
	find . -type d -name "dist" -prune -exec rm -rf {} +
	find . -type d -name "build" -prune -exec rm -rf {} +
	find . -type d -name ".next" -prune -exec rm -rf {} +
	find . -type d -name ".vite" -prune -exec rm -rf {} +
	find . -type d -name ".turbo" -prune -exec rm -rf {} +

nuke: ## Clean + drop docker volumes + remove .venv
	$(MAKE) clean
	docker compose down -v
	rm -rf .venv

## ----------------------------------------------------------------
## Anchors
## ----------------------------------------------------------------

anchor-fabric-up: ## Boot local Fabric network
	bash anchors/fabric/scripts/network-up.sh

anchor-fabric-down: ## Tear down Fabric network
	bash anchors/fabric/scripts/network-down.sh

anchor-fabric-deploy: ## Deploy Go chaincode to Fabric
	bash anchors/fabric/scripts/deploy-chaincode.sh

anchor-hedera-test: ## Hedera testnet sanity check
	bash anchors/hedera/scripts/testnet-check.sh

anchor-ethl2-test: ## Ethereum L2 testnet sanity check
	bash anchors/ethl2/scripts/testnet-check.sh

## ----------------------------------------------------------------
## SDK
## ----------------------------------------------------------------

sdk-build: ## Build Python SDK wheel
	cd sdk/python && uv build

sdk-publish-test: ## Publish SDK to TestPyPI
	cd sdk/python && twine upload --repository testpypi dist/*

sdk-publish: ## Publish SDK to PyPI (with safety prompt)
	@read -p "Publish SDK to PRODUCTION PyPI? Type 'yes' to confirm: " confirm && [ "$$confirm" = "yes" ] || (echo "Aborted." && exit 1)
	cd sdk/python && twine upload dist/*

## ----------------------------------------------------------------
## Frontend
## ----------------------------------------------------------------

portal-dev: ## Auditor portal dev server
	cd auditor-portal && pnpm dev

portal-build: ## Auditor portal production build
	cd auditor-portal && pnpm build

dashboard-dev: ## Operator dashboard dev server
	cd dashboard && pnpm dev

dashboard-build: ## Operator dashboard production build
	cd dashboard && pnpm build

## ----------------------------------------------------------------
## Demos / Helpers
## ----------------------------------------------------------------

smoke: ## Smoke test end-to-end
	bash scripts/smoke.sh

tamper-demo: ## Run tamper-detection demo
	bash scripts/tamper_demo.sh

verify-event: ## Verify event: make verify-event EVENT_ID=xxx
	@if [ -z "$(EVENT_ID)" ]; then echo "Usage: make verify-event EVENT_ID=<id>"; exit 1; fi
	curl -sS "http://localhost:8000/v1/events/$(EVENT_ID)/verify" | python3 -m json.tool
