# Lending core design note

**Reader:** an engineer or reviewer changing the lending core under
`contracts/cross-chain/src/lending/`, or checking how its accounting and price handling work.

**Status (2026-11-30):** `LendingMarket` and its oracle layer exist and are
tested. Nothing is deployed. There has been no external audit.

## The market in one paragraph

A `LendingMarket` holds one collateral token and lends one loan token, priced by one oracle,
with interest from one rate model. Suppliers deposit the loan token and receive supply shares.
Borrowers post collateral and borrow up to `maxLtv` of its value. Anyone may liquidate a
position whose debt exceeds `liquidationLtv` of its collateral value, repaying debt and taking
collateral worth `liquidationIncentive` times what they repaid. All parameters are immutable.
There is no owner, no proxy and no pause.

```mermaid
flowchart LR
    S[Supplier] -->|supply / withdraw<br/>loan token| M[LendingMarket]
    B[Borrower] -->|supplyCollateral / withdrawCollateral| M
    B -->|borrow / repay| M
    L[Liquidator] -->|liquidate: repay debt,<br/>take collateral + bonus| M
    M -->|price| O[IOracle]
    M -->|borrowRate| R[IRateModel]
```

## Accounting

| State | Meaning |
|---|---|
| `totalSupplyAssets`, `totalSupplyShares` | What suppliers are owed in loan tokens, and the shares that split it. |
| `totalBorrowAssets`, `totalBorrowShares` | What borrowers owe in loan tokens, and the shares that split it. |
| `supplyShares[u]`, `borrowShares[u]`, `collateral[u]` | Per-user positions. |
| `totalBadDebt` | Debt written off so far. |

**Interest.** Every state-changing call first runs `accrueInterest()`. It computes
`interest = totalBorrowAssets * (e^(rate * elapsed) - 1)` (third-order Taylor expansion) and
adds it to both `totalBorrowAssets` and `totalSupplyAssets`. A borrow share therefore owes
more and a supply share is worth more, with no per-user loop. The ratio of assets to shares
is the interest index. All interest goes to suppliers; there is no protocol fee.

**Debt is in tokens.** A position's debt is `borrowShares * totalBorrowAssets / totalBorrowShares`
loan tokens. Its value is computed from the oracle only when a check needs it, so a change in
the loan token's price changes the debt's value at once.

**Health.** A position is within a limit when
`debt <= collateral * price / 1e36 * ltv`. Borrowing and withdrawing collateral need
`maxLtv`; liquidation needs debt above `liquidationLtv`. The constructor enforces
`0 < maxLtv < liquidationLtv < 1` and `liquidationLtv * liquidationIncentive < 1`, so a
position at the threshold always holds enough collateral to pay the bonus.

**Liquidation.** The liquidator names how many borrow shares to repay; there is no close
factor. Seized collateral is `repaidAssets * incentive / price`. If that exceeds the
position's collateral, the liquidator takes all of it and repays only what it covers.

**Bad debt.** If a liquidation leaves a position with debt and no collateral, the remaining
debt is removed from `totalBorrowAssets` and from `totalSupplyAssets`, added to
`totalBadDebt`, and announced with a `BadDebt` event. Every supplier of that market takes the
loss in proportion to their shares. Other markets are unaffected.

**Rounding.** Every conversion rounds in the market's favour: supply shares minted down and
burned up, borrow shares added up and repaid down, debt rounded up and collateral value down.
The share maths adds 1e6 virtual shares and 1 virtual asset, which makes the first-depositor
share-inflation attack lose the attacker's donation (`test_InflationAttackIsUnprofitable`).

**Native ETH.** The market handles ERC-20 tokens only. ETH is wrapped to WETH before it
reaches the market, so it is liquidated like any other collateral.

## Oracle layer

One market has one oracle. `IOracle.price()` returns how many loan-token base units one
collateral-token base unit is worth, scaled by 1e36:

```text
loanValue = collateralAmount * price() / 1e36
```

`price()` either returns a price it trusts or reverts with a typed error. It never returns a
fallback or last-known value.

```mermaid
flowchart LR
    M[Lending market] -->|price| O[ChainlinkOracle]
    O --> S{Sequencer up<br/>past grace period?}
    S -- no --> R1[revert SequencerDown /<br/>SequencerGracePeriod]
    S -- yes --> C[Read collateral/USD feed]
    C --> V{answer > 0, round complete,<br/>age <= maxAge, within bounds?}
    V -- no --> R2[revert InvalidPrice / IncompleteRound /<br/>StalePrice / PriceOutOfBounds]
    V -- yes --> L[Read loan/USD feed, same checks]
    L --> P[price = scale * collateralUsd / loanUsd]
    E[ExchangeRateOracle] -. overrides collateral read .-> C
    E --> X[underlyingUsd * min of reported rate and growth cap]
```

| Contract | What it does |
|---|---|
| `IOracle.sol` | The interface and the typed errors. |
| `ChainlinkFeed.sol` | Library: reads one feed and rejects zero or negative answers, incomplete rounds, stale or future timestamps and out-of-bounds answers. Checks the L2 sequencer uptime feed. |
| `ChainlinkOracle.sol` | Collateral/USD over loan/USD, rescaled for token and feed decimals. An unset loan feed means the loan token is exactly 1 USD. Immutable, no owner. |
| `ExchangeRateOracle.sol` | Composite for a wrapped or yield-bearing token. Multiplies the underlying's USD price by the token's exchange rate, capped at `snapshotRate * (1 + maxYearlyGrowth * elapsed)`. Decreases pass through at once. Feed bounds apply to the underlying answer. |

### Choosing parameters

| Parameter | Rule |
|---|---|
| `maxAge` | The feed's heartbeat plus a margin (10 minutes for 1-hour feeds, 1 to 2 hours for daily feeds). |
| `minAnswer` / `maxAnswer` | A band that real prices never leave, so a broken feed reverts instead of pricing at an absurd value. `maxAnswer = 0` disables the upper bound. A stablecoin loan feed gets a peg band, for example 0.90 to 1.10. |
| `sequencerGracePeriod` | 1 hour on L2s with a sequencer feed; the sequencer feed is unset on Ethereum. |
| `maxYearlyGrowthBps` | Above the asset's realistic yield, for example 1,000 (10%) for staked ETH. |

## Oracle failure behaviour

When `price()` reverts, any action that needs a price reverts with it. This covers a stale
feed, a feed frozen outside market hours (tokenized equities and treasuries pause at weekends
and holidays), a down or just-restarted sequencer, and an out-of-bounds answer.

| Action | Needs a price | While the oracle reverts |
|---|---|---|
| Supply loan tokens | no | open |
| Withdraw supplied loan tokens | no (liquidity only) | open |
| Add collateral | no | open |
| Repay | no | open |
| Withdraw collateral, no debt | no | open |
| Withdraw collateral, with debt | yes | **stopped** |
| Borrow | yes | **stopped** |
| Liquidate | yes | **stopped** |

**Why liquidation stops too.** A frozen price is wrong in an unknown direction. Liquidating
against it either seizes collateral from a borrower who is solvent at the real price, or lets
a liquidator take collateral at a discount the reopening price will not support. Both are
worse than waiting. The cost is gap risk: the price can reopen past the liquidation line.
The market covers it in two ways:

- The spread between maximum loan-to-value and liquidation threshold is set per market, wider
  for assets that close (for example 10 points or more for a tokenized equity).
- If a gap leaves a position with debt above its collateral, the shortfall is recorded as bad
  debt and shared across that market's suppliers, with an event.

Users can always reduce their risk (repay, add collateral) while the price is unavailable.

## What is deliberately left out

- No stable-rate borrowing, flash loans, routing to other protocols, governance or fee switch.
- No cross-chain messaging in the core. Why, and the small tested CCIP example that remains:
  [ADR: cross-chain leaves the lending core](ADR-CROSS-CHAIN-SCOPE.md).
- No fee-on-transfer or rebasing loan or collateral tokens: accounting assumes the amount
  transferred is the amount received.
- No close factor: in an isolated market a full liquidation is simpler and limits bad debt.
- No fallback oracle and no last-good-price cache: a second source doubles the attack surface
  and a cached price is exactly the frozen-price problem above.
- No TWAP of on-chain pools: thin pools are cheap to move.
- No admin setters: a market's oracle and its parameters are fixed at deployment. Changing
  them means deploying a new market.

## Tests

```bash
cd contracts/cross-chain
forge test --match-path 'test/lending/*'
forge test --match-contract KnownFlawsFixed -vv   # the original vault's flaws, inverted
forge test --match-contract LendingMarketInvariantTest   # 7 stateful invariants
FOUNDRY_PROFILE=nightly forge test --match-path 'test/lending/*'   # deeper, as nightly CI
E2E_LIVE=1 ETH_RPC_URL=... BASE_RPC_URL=... forge test --match-path '*fork*' -vv
```

The invariant handler supplies, withdraws, borrows, repays, moves collateral, liquidates,
advances time and moves the price across four actors. Each invariant was shown to fail when
its matching bug was injected. Slither runs on `src/lending/` and blocks CI; accepted
findings are in `contracts/cross-chain/SLITHER_BASELINE.md`.

The fork tests price ETH in USDC from the live Chainlink feeds on Ethereum and on Base (with
the Base sequencer check). Without `E2E_LIVE=1` they show as `[SKIP: ...]` with the reason;
with it and a missing RPC URL they fail.
