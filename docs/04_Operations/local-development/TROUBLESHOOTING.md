# Troubleshooting

For a contributor whose local chain or risk desk does not behave. Each entry gives the
symptom, the check and the fix.

## Anvil won't start

**Symptom:** `make local-full` fails or `docker compose ps` shows `anvil` unhealthy.

```bash
docker compose ps
docker compose logs anvil
docker compose down -v && make local-full   # reset
```

If the image pull fails, run Anvil on the host instead: `anvil --port 8545`.

## Port already in use

**Symptom:** `bind: address already in use`.

```bash
make local-check-ports           # finds the process on 8545 and offers to stop it
ANVIL_HOST_PORT=8546 make local-full   # or move Anvil to another port
```

## Contract deployment fails

**Symptom:** `forge script` errors.

```bash
cast chain-id --rpc-url http://localhost:8545   # expect 31337
git submodule update --init --recursive         # missing forge-std or OpenZeppelin
make local-deploy-contracts
```

## The risk desk can't reach the chain

**Symptom:** `riskdesk feed` exits 2 or 3.

- Exit 2 means no RPC URL: set `RISKDESK_RPC_URL=http://localhost:8545` or pass `--rpc`.
- In the container, the chain is `http://anvil:8545`; compose sets it for you.
- Exit 3 prints the failed call. A connection error means the chain is down; an `eth_call`
  error usually means the address is not an aggregator. Check it with
  `cast code <address> --rpc-url http://localhost:8545`.

## Integration tests fail with a missing binary

**Symptom:** `anvil not found on PATH` or `forge not found on PATH`.

Install Foundry 1.11.0 (`.tool-versions`) and put its `bin` directory on `PATH`. The tests
fail rather than skip on purpose.

## Reset everything

```bash
make local-down          # stops containers and removes the riskdesk-data volume
rm -rf .riskdesk/        # host-side findings
make local-full
```
