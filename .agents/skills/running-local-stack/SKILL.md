---
name: running-local-stack
description: |
  How to bring up Lendprint locally (docker compose: an Anvil chain and the riskdesk CLI),
  deploy the lending market to it, and point the risk desk at it — including the non-obvious
  gotchas (port collisions, fresh-Anvil address determinism, submodules). Use when starting
  the local chain or running the risk desk against it.
  Do NOT use for cloud/Terraform — that lives in the fusion-prime-iac repo.
version: 2.0.0
allowed-tools: Read Bash Edit Grep
metadata:
  author: akoita
---
# Running the local stack

**Local is the only supported environment.** No cloud environment exists (cost posture —
see ADR-001 in `fusion-prime-iac`). Never assume a deployed service is reachable.

The stack is one Anvil chain. The risk desk is a CLI, not a server: run it on the host with
`uv run riskdesk`, or in its container with `docker compose run --rm riskdesk`.

```bash
make local-full                 # start Anvil on :8545 and wait until healthy
make local-deploy-contracts     # deploy the lending market; addresses in contracts/deployments/lending-31337.json
export RISKDESK_RPC_URL=http://localhost:8545
uv run riskdesk feed <aggregator-address>
make local-down                 # stop and remove volumes
```

## Gotchas (each one cost a debugging session)

- **Port collisions.** The Anvil host port is `ANVIL_HOST_PORT` (default 8545);
  `make local-check-ports` checks it first. A fixed `container_name` still means two copies
  of this stack cannot coexist.
- **Inside the container, the chain is `http://anvil:8545`**, not `localhost`. Compose sets
  `RISKDESK_RPC_URL` to it; override it only to point at another chain.
- **Read contract addresses from the deployment file.** `make local-deploy-contracts` writes
  `contracts/deployments/lending-<chainId>.json` (31337 on Anvil). A fresh Anvil gives the
  same addresses, a reused one does not; never hardcode them.
- **Risk desk state is a file.** Findings go to `RISKDESK_DB` (default
  `.riskdesk/riskdesk.sqlite3`, the `riskdesk-data` volume in Docker). Delete it to start
  clean.
- **Git submodules.** Contracts need `git submodule update --init --recursive` (forge-std,
  OpenZeppelin), especially in a fresh worktree.

## Bring-up checklist
```bash
make version          # prerequisites
make local-full       # start Anvil
docker compose ps     # anvil reports healthy
make local-deploy-contracts
```
