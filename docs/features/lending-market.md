# Lending market

One isolated lending market: suppliers lend a loan token, borrowers post one collateral
token and borrow against it, and unhealthy positions are liquidated. Status: `available`
on local Anvil, proven by the Foundry suite that runs in CI and in a weekly deep run.

## What it does

- Supply and withdraw the loan token; supply shares earn the interest borrowers pay.
- Post and withdraw collateral, borrow up to `maxLtv`, repay by assets or by shares.
- Liquidate a position above `liquidationLtv`, with a bonus to the liquidator; debt the
  collateral cannot cover is written off against suppliers and counted in `totalBadDebt`.
- Price collateral through `ChainlinkOracle` (staleness, bounds, sequencer and rate-cap
  checks). While the oracle reverts, borrowing, withdrawing collateral against debt and
  liquidation stop; everything that reduces risk stays open.

The design, accounting and oracle behaviour are in [LENDING_CORE.md](../02_Architecture/architecture/LENDING_CORE.md).

## Where it runs

| Runtime | State |
| --- | --- |
| Foundry tests | Unit, fuzz, 7 stateful invariants, known-flaw scenarios; CI and weekly deep run |
| Local Anvil | `make local-deploy-contracts` deploys test tokens, hand-set feeds (`// MOCK:`), the oracle, the rate model and one market |
| Testnet, mainnet | Not deployed. No external audit |

## How to use it

```bash
anvil &
make local-deploy-contracts
cat contracts/deployments/lending-31337.json      # contract name -> address
```

Any client reads and writes the market with `cast` or a library such as viem, using the
ABI in `contracts/abi/LendingMarket.json`. The contract gate fails when that file differs
from the build.

## How to test it

```bash
cd contracts/cross-chain
forge test --match-path 'test/lending/*'
FOUNDRY_PROFILE=nightly forge test --match-path 'test/lending/*'
```

## Surfaces

| Surface | Where |
| --- | --- |
| Contracts | `contracts/cross-chain/src/lending/` |
| ABI | `contracts/abi/LendingMarket.json` |
| Web app | none; the web app was retired |
| Agent | Contract calls; no API or MCP tool |

## Limits

- One market per collateral and loan pair; no factory.
- No fee-on-transfer or rebasing tokens.
- No web app and no off-chain liquidation bot.
- Machine-checked proofs cover supply, withdraw, collateral, borrow, repay and interest
  accrual, and `liquidate` on a proofs-only build that treats `mulDiv` as any function.
  The position-health properties are stated and not proved.

## Related

- [Formal specification and proofs](../02_Architecture/security/FORMAL_SPECIFICATION.md)
- [Self-audit of the original vault](../02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md)
- Skills: `contract-testing`, `deploying-contracts`
