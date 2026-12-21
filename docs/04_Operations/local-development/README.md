# Local Development Guide

For a contributor running Lendprint locally: one Anvil chain, the lending market and
the risk desk.

## Quick Start

```bash
make local-full                  # Anvil on :8545
make local-deploy-contracts
uv sync --locked && uv run riskdesk --help
```

## Host Prerequisites

Before running the local multichain workflow, make sure these host tools are installed:

- Foundry with `forge`, `cast`, and `anvil` on `PATH`
- Python 3.13 and uv for the risk desk
- Docker Engine 24+ for `make local-full` (optional: `anvil` alone works too)
- `jq` for deployment/config scripting
- `ss` and `fuser` for port cleanup checks on Linux

Recommended verification:

```bash
forge --version
cast --version
anvil --version
docker --version
python3 --version
jq --version
```

## Ports

| Container | Port | Health check |
|---|---|---|
| Anvil | 8545 (`ANVIL_HOST_PORT`) | `cast client --rpc-url http://localhost:8545` |
| riskdesk | none: a CLI run with `docker compose run --rm riskdesk` | `riskdesk --version` |

Findings from the containerised risk desk live in the `riskdesk-data` volume.

## Make Commands

```bash
# Single-chain local development
make local-full              # Start the local stack
make local-deploy-contracts  # Deploy the lending market to Anvil (addresses: contracts/deployments/lending-31337.json)
make local-logs              # Tail all logs
make local-down              # Stop and clean up

# Multi-chain local development (default: 3 chains)
make local-multichain        # Start 3 Anvil chains (Ethereum, Polygon, Base)
make local-multichain-full   # Start and health-check in one command
make local-multichain-healthcheck # Smoke test RPC connectivity + chain IDs
make local-multichain-stop   # Stop all Anvil networks
make local-multichain CHAINS=2 # Optional: start N chains instead
```

## Multi-Chain Testing

Start several local Anvil chains, for example to run the CCIP example's two-chain test. No contracts are deployed to them automatically.

### Quick Start

```bash
# Start 3 local chains
make local-multichain-full

# Verify all 3 chains are reachable and report the expected IDs
make local-multichain-healthcheck
```

> **Config file**: Chain configuration saved to `config/local-multichain.json`

### Chain Allocation

| Chain | ID | Port | RPC URL |
|-------|------|------|---------|
| Ethereum | 31337 | 31447 | http://localhost:31447 |
| Polygon | 31338 | 31448 | http://localhost:31448 |
| Base | 31339 | 31449 | http://localhost:31449 |

> Note: Ports configured in `config/networks.json`. Use `CHAINS=N` to start a different number of chains.

### Configuration

#### State Persistence

Blockchain state is saved to `.anvil-state/`, so chain state survives restarts:

```bash
# Normal restart - state persists
make local-multichain-stop
make local-multichain CHAINS=3   # Reloads saved state

# Fresh start - reset everything
rm -rf .anvil-state/
make local-multichain CHAINS=3
```

## Testing

### Quick Commands

```bash
cd contracts/cross-chain
forge test                                   # lending market, oracle, CCIP example
forge test --match-path 'test/lending/*'     # the lending core only
FOUNDRY_PROFILE=nightly forge test           # deeper invariant and fuzz runs
```

### Python Tests

```bash
uv run pytest tests/unit          # risk desk, no chain
uv run pytest tests/integration   # risk desk against Anvil (needs anvil and forge)
uv run pytest tests/guards        # repo guards
```

Workflow tests across the chain and the risk desk are planned, not built. See the
[testing strategy](../../05_Processes/testing/README.md).

## Troubleshooting

**Anvil not healthy?**
```bash
docker compose logs anvil
```

**Port already in use?**
```bash
make local-check-ports  # Find and optionally kill blocking processes
```

**Stale risk desk findings?** Delete `.riskdesk/riskdesk.sqlite3` (host) or run
`docker compose down -v` (container volume).

**Reset everything:**
```bash
make local-down && make local-full
```
