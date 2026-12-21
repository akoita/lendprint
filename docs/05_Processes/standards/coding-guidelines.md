# Lendprint Coding Guidelines

## Languages
- **Solidity** (via Foundry) for smart contracts with consistent pragma versions, SPDX identifiers, and NatSpec documentation.
- **Python** (3.13) for the `riskdesk` package, with type hints checked by mypy.

## General Principles
- Enforce domain-driven design boundaries: domain logic lives in `domain/`, external integrations in `adapters/`.
- Prefer dependency inversion via interfaces/abstract classes to enable testability.
- Follow hexagonal architecture and saga patterns as outlined in `AGENTS.md`.
- Use linting/formatting tools consistently (Ruff, Black, `forge fmt`).
- Ensure all changes include automated tests or rationale for lack thereof.

## Smart Contracts (Solidity)
- Use latest stable Solidity version supported by Foundry; pin versions in `foundry.toml`.
- Apply modular contract patterns (facets, proxies) as required; document upgrade paths.
- Write comprehensive Forge tests with fuzzing and invariant checks.
- Emit structured events for critical state changes; avoid using `tx.origin`.
- Use OpenZeppelin libraries when applicable; document deviations.

## Python (`src/riskdesk/`)
- Use uv for dependencies; commit `uv.lock` and install with `uv sync --locked`.
- Keep the hexagonal layout: `domain/` is stdlib-only and declares ports, `adapters/`
  implement them, `app/` wires them. `tests/unit/test_domain_is_pure.py` enforces the first.
- Tests: pytest; integration tests against a real Anvil chain, never a mocked RPC.

## Infrastructure & Automation
- Terraform code follows HashiCorp style conventions; modules named by bounded context.
- Cloud Build/Deploy configs stored under `infra/cloud-build` and `infra/cloud-deploy` with consistent naming.
- Scripts in `scripts/` must be idempotent and shellcheck clean.
- Document new automation in relevant README and sprint notes.

## Reviews & CI
- Require peer review for all PRs; ensure agents impacted are tagged.
- CI pipelines must run lint, test, and security checks before merge.
- No direct pushes to `main` except via approved PRs/automation.
- Maintain changelog per module where relevant (risk desk, contracts).
