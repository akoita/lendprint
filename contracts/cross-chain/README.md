# Lending core (Foundry project)

For an engineer working on the lending market. The project overview is in
[`contracts/README.md`](../README.md); the design is in
[LENDING_CORE.md](../../docs/02_Architecture/architecture/LENDING_CORE.md).

```bash
forge build
forge test                                        # unit, fuzz, invariants, examples
FOUNDRY_PROFILE=nightly forge test                # deeper invariant and fuzz runs
uv run --locked --no-sync slither .               # blocking in CI; see SLITHER_BASELINE.md
```

Deploy to a local chain with `make local-deploy-contracts` from the repository root; the
`deploying-contracts` skill has the details.
