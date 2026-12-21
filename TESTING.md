# Testing

For a contributor who needs to run the tests before a pull request. Where each kind of test
belongs is in the [testing strategy](docs/05_Processes/testing/README.md).

## Run everything CI runs

```bash
make check                   # the pre-PR gate: suites for what changed against origin/main
make check-all               # every suite
make test                    # risk desk tests, then the contract suite
```

## Risk desk (Python)

The risk desk tests live in `tests/`. Integration tests start a real Anvil chain and deploy a
test aggregator with `forge create`, so they need Foundry on `PATH`. A missing binary fails
the test; it never skips.

```bash
uv sync --locked
uv run pytest tests/unit                 # pure domain, CLI, SQLite store, notifiers
uv run pytest tests/integration          # Chainlink feed reads against Anvil
uv run pytest -m unit                    # by marker: unit, integration, e2e_live
```

## Smart contracts

```bash
cd contracts/cross-chain
forge test -vvv              # standard run with verbose output
forge test --gas-report      # with gas reporting
forge test --fuzz-runs 256   # more fuzz iterations
```

## CI pipeline

The CI workflow (`.github/workflows/ci.yml`) runs on every pull request to `main`.
Suites run only for the paths they cover; `status` aggregates them.

| Job | What it runs |
|---|---|
| Repo Standards | Secret scan, docs policy, toolchain pins, docs check, baseline audit; every run |
| Smart Contracts | Forge build, the exported ABI check, test and format check, then Slither against the reviewed baseline |
| Risk Desk | Black, isort, Ruff, mypy and Bandit, the repo guards, then `pytest` on `tests/unit` and `tests/integration` with coverage |
| Local Stack | `docker compose up --wait`, then `riskdesk --version` in its container |

See [.github/workflows/README.md](.github/workflows/README.md) for details.
