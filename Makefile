# Lendprint - Makefile
# Convenience shortcuts for common development tasks

.PHONY: help build deploy test clean check check-all lint

# Colors for output
BLUE := \033[0;34m
GREEN := \033[0;32m
YELLOW := \033[1;33m
NC := \033[0m# No Color

# Default target
.DEFAULT_GOAL := help

help: ## Show this help message
	@echo "$(BLUE)Lendprint - Available Commands$(NC)"
	@echo ""
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  $(GREEN)%-20s$(NC) %s\n", $$1, $$2}'
	@echo ""
	@echo "$(YELLOW)Examples:$(NC)"
	@echo "  make check            # Run the pre-PR quality gate"
	@echo "  make local-full       # Start the local stack"

## Deploy Commands

deploy: ## Deployments live in akoita/fusion-prime-iac (ADR-001)
	@echo "Deployments are owned by the infrastructure repo:"
	@echo "  https://github.com/akoita/fusion-prime-iac → Actions → Deploy"
	@echo "(gh workflow run deploy.yml -R akoita/fusion-prime-iac -f services=all)"

## Quality Gate

check: ## Run the full pre-PR quality gate (fast checks + suites for changed modules)
	@./scripts/check.sh

check-all: ## Run the quality gate with every suite, changed or not
	@./scripts/check.sh --all

## Published reports

site: ## Build the static site and JSON tree from the approved reports in reports/ into site/
	uv run riskdesk site reports --out site --scoreboard tests/snapshots/backtest/scoreboard.json

## Test Commands

test: ## Run the risk desk and contract test suites
	@echo "$(BLUE)Running all tests...$(NC)"
	uv run pytest
	cd contracts/cross-chain && forge test

test-contracts: ## Run smart contract tests
	@echo "$(BLUE)Running contract tests...$(NC)"
	cd contracts/cross-chain && forge test -vvv

## Local Development Commands

local-check-ports: ## Check and optionally free required ports
	@./scripts/setup/check-ports.sh

local-full: local-check-ports ## Start the local stack (an Anvil chain; run riskdesk with docker compose run)
	@echo "$(BLUE)Starting full local stack...$(NC)"
	docker compose up -d --wait
	@echo "$(GREEN)✓ Anvil is up. Try: docker compose run --rm riskdesk --help$(NC)"

local-deploy-contracts: ## Deploy the lending market to local Anvil; addresses go to contracts/deployments/lending-31337.json
	@echo "$(BLUE)Deploying the lending market to local Anvil...$(NC)"
	cd contracts/cross-chain && forge script script/DeployLendingMarketLocal.s.sol --rpc-url http://localhost:8545 \
		--broadcast --private-key 0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80

local-logs: ## Tail all service logs
	@echo "$(BLUE)Tailing all service logs (Ctrl+C to stop)...$(NC)"
	docker compose logs -f

local-down: ## Stop all local services and clean up
	@echo "$(BLUE)Stopping all local services...$(NC)"
	docker compose down -v
	./scripts/setup/stop-anvil-networks.sh 2>/dev/null || true
	@echo "$(GREEN)✓ All services stopped$(NC)"

## Multi-Chain Commands

CHAINS ?= 3

local-multichain: ## Start N Anvil chains (default: 3)
	@echo "$(BLUE)Starting $(CHAINS) local Anvil chains...$(NC)"
	./scripts/setup/start-anvil-networks.sh $(CHAINS)

local-multichain-healthcheck: ## Verify all running chains respond with the expected chain ID
	@echo "$(BLUE)Checking local Anvil chain health...$(NC)"
	./scripts/setup/check-multichain-health.sh

local-multichain-stop: ## Stop all Anvil networks
	@echo "$(BLUE)Stopping Anvil networks...$(NC)"
	./scripts/setup/stop-anvil-networks.sh

local-multichain-full: local-multichain local-multichain-healthcheck ## Start N chains and check they respond
	@echo "$(GREEN)✓ Multi-chain environment ready!$(NC)"

## Development Commands

setup: ## Setup development environment
	@echo "$(BLUE)Setting up development environment...$(NC)"
	@echo "Installing Forge..."
	@curl -L https://foundry.paradigm.xyz | bash
	@echo "Installing uv (pin in .tool-versions)..."
	@curl -LsSf https://astral.sh/uv/$$(awk '$$1=="uv"{print $$2}' .tool-versions)/install.sh | sh
	@echo "$(GREEN)✓ Setup complete$(NC)"

setup-pre-commit: ## Setup pre-commit hooks
	@echo "$(BLUE)Setting up pre-commit hooks...$(NC)"
	./scripts/setup-pre-commit.sh
	@echo "$(GREEN)✓ Pre-commit setup complete$(NC)"

pre-commit: ## Run all pre-commit hooks
	@echo "$(BLUE)Running pre-commit hooks...$(NC)"
	uv run --locked pre-commit run --all-files
	@echo "$(GREEN)✓ Pre-commit checks complete$(NC)"

pre-commit-update: ## Update pre-commit hooks
	@echo "$(BLUE)Updating pre-commit hooks...$(NC)"
	uv run --locked pre-commit autoupdate
	@echo "$(GREEN)✓ Pre-commit hooks updated$(NC)"

clean: ## Clean build artifacts
	@echo "$(BLUE)Cleaning build artifacts...$(NC)"
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	cd contracts/cross-chain && forge clean || true
	@echo "$(GREEN)✓ Clean complete$(NC)"

fmt: ## Format code
	@echo "$(BLUE)Formatting code...$(NC)"
	cd contracts/cross-chain && forge fmt
	uv run black src/riskdesk/ tests/ && uv run isort src/riskdesk/ tests/
	@echo "$(GREEN)✓ Format complete$(NC)"

lint: ## Lint Python exactly as CI does (black, isort, ruff)
	@echo "$(BLUE)Linting code...$(NC)"
	uv run black --check src/riskdesk/ tests/
	uv run isort --check-only src/riskdesk/ tests/
	uv run ruff check src/riskdesk/ tests/
	@echo "$(GREEN)✓ Lint complete$(NC)"

## Documentation Commands

docs: ## Generate documentation
	@echo "$(BLUE)Generating documentation...$(NC)"
	cd contracts/cross-chain && forge doc
	@echo "$(GREEN)✓ Documentation generated$(NC)"

docs-serve: ## Serve documentation locally
	@echo "$(BLUE)Serving documentation at http://localhost:8080$(NC)"
	cd contracts/cross-chain/docs && python3 -m http.server 8080

## Utility Commands

version: ## Show versions of tools
	@echo "$(BLUE)Tool Versions:$(NC)"
	@echo "  Forge:      $$(forge --version 2>/dev/null | head -n1 || echo 'Not installed')"
	@echo "  uv:         $$(uv --version 2>/dev/null || echo 'Not installed')"
	@echo "  Terraform:  $$(terraform version -json 2>/dev/null | jq -r .terraform_version || echo 'Not installed')"
	@echo "  gcloud:     $$(gcloud version --format='value(\"Google Cloud SDK\")' 2>/dev/null || echo 'Not installed')"
	@echo "  Docker:     $$(docker --version 2>/dev/null || echo 'Not installed')"
