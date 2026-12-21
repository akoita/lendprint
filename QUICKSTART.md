# Quickstart

Get a local chain running, deploy the lending market to it, and point the risk desk at it.

**Local is the only supported environment** — no cloud environment exists (cost posture), so
never assume a deployed service is reachable. This page is the fast path only. The full
bring-up procedure and the non-obvious gotchas live in the
`running-local-stack` skill ([`.agents/skills/running-local-stack/SKILL.md`](.agents/skills/running-local-stack/SKILL.md)).

---

## Prerequisites

| Tool | Notes |
|---|---|
| Docker + Compose v2 | optional: runs Anvil and the risk desk in containers |
| Foundry (`forge`, `cast`, `anvil`) | contracts — `curl -L https://foundry.paradigm.xyz \| bash` |
| Python 3.13 + [uv](https://docs.astral.sh/uv/) | the risk desk (`uv sync --locked`) |
| `make` | entry point for every command below |

Contracts depend on forge submodules (forge-std, OpenZeppelin). In a fresh clone or worktree:

```bash
git submodule update --init --recursive
make version              # print the versions of the tools found on PATH
```

---

## Quick start

```bash
make local-full           # start Anvil on :8545 (docker compose)
docker compose ps         # anvil should report healthy
```

`make local-full` runs a port pre-check first; if it reports a collision, see the skill.

To work against the stack interactively:

```bash
make local-deploy-contracts   # deploy the lending market to Anvil; addresses go to contracts/deployments/lending-31337.json
uv sync --locked              # install the risk desk
export RISKDESK_RPC_URL=http://localhost:8545
uv run riskdesk feed <aggregator-address>   # read and check a Chainlink-style feed
uv run riskdesk findings                    # what it recorded, newest first
```

---

## Verify it worked

- `docker compose ps` — `anvil` reports `healthy`. `up` but not `healthy` is not ready.
- `cast block-number --rpc-url http://localhost:8545` answers.
- `uv run riskdesk feed <address>` exits 0 for a fresh feed, 1 when it records findings,
  2 when no RPC URL is set and 3 when the chain read fails.

---

## Common commands

| Task | Command |
|---|---|
| Contract suite (the headliner) | `cd contracts/cross-chain && forge test` |
| One contract test | `cd contracts/cross-chain && forge test --match-test <name> -vvv` |
| Gas report | `cd contracts/cross-chain && forge test --gas-report` |
| Risk desk tests | `uv run pytest` (integration tests need `anvil` and `forge`) |
| Risk desk in Docker | `docker compose run --rm riskdesk --help` |
| Format | `make fmt` |
| Lint | `make lint` |
| Tail logs | `make local-logs` |
| Teardown (removes volumes) | `make local-down` |

`make help` lists every target.

---

## Troubleshooting

Start with the `running-local-stack` skill — it documents the gotchas that have each cost a
debugging session: port collisions, fresh-Anvil address determinism, and submodules.

For anything beyond bring-up, see
[`docs/04_Operations/local-development/`](docs/04_Operations/local-development/) —
notably the port table in its [`README.md`](docs/04_Operations/local-development/README.md)
and [`TROUBLESHOOTING.md`](docs/04_Operations/local-development/TROUBLESHOOTING.md).

---

## Where next

- [`README.md`](README.md) — what this repo is, the architecture, the reviewer's path.
- [`docs/features/README.md`](docs/features/README.md) — what exists today, feature by
  feature, with a status for each.
- [`docs/README.md`](docs/README.md) — the documentation index.
- [`AGENTS.md`](AGENTS.md) — the coding standards every change is held to.
