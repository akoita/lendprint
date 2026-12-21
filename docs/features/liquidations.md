# Liquidations

A lending-market position above its liquidation LTV can be liquidated on-chain. Status:
`partial`: the contract path is tested, but no off-chain bot finds and liquidates
positions.

## What it does

- **On-chain.** `LendingMarket.liquidate(borrower, repaidShares)` repays debt of an
  unhealthy position and transfers collateral plus the liquidation bonus to the caller.
  When the collateral runs out, the remaining debt is written off as bad debt.
- **Off-chain.** Nothing yet. The old liquidation bot watched the original vault and
  was removed with the services. The [risk desk](risk-monitoring.md) computes
  liquidation prices but holds no keys and sends no transactions.

## Where it runs

| Runtime | State |
| --- | --- |
| Foundry tests | Partial, full and bad-debt liquidations; the `OnlyUnhealthyPositionsAreLiquidated` invariant |
| Local stack | Call `liquidate` on Anvil after `make local-deploy-contracts` |
| Public testnet | Not deployed |

## How to test it

```bash
cd contracts/cross-chain && forge test --match-test Liquidat
```

## Surfaces

| Surface | Where |
| --- | --- |
| Contract | `contracts/cross-chain/src/lending/LendingMarket.sol` (`liquidate`, `isHealthy`) |
| Web app | none |
| Agent | Contract calls |

## Limits

- No off-chain liquidator: someone must call `liquidate` directly.
- No test liquidates on a forked chain end to end.

## Related

- [Lending market](lending-market.md)
