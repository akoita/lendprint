# Self-audit of the original vault

**Reader:** an engineer or reviewer judging how the lending contracts were checked, and what
was wrong before the rebuild. **Status:** self-review by the project author, 2026-11-30.

> **This is not an external audit.** No third party has reviewed these contracts. Do
> not use them with real funds; see [SECURITY.md](../../../SECURITY.md).

## Summary

The original vault had six design flaws in its accounting, liquidation and deployment paths,
plus a test and analysis setup that could not catch them. Four of the flaws make the protocol
insolvent or lock users' funds under ordinary market moves.

Every flaw is reproduced by a test that **passes while the flaw is present** on the old code,
and the same scenario is asserted **fixed** against the new isolated lending market. The
mechanism is described in the [regression test README](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/README.md).

| # | Finding | Severity | Fixed by |
|---|---|---|---|
| F-1 | Borrow limit equals the liquidation threshold | High | Separate `maxLtv` and `liquidationLtv` |
| F-2 | Debt stored as a USD snapshot | Critical | Debt held in borrow shares, valued at the current price |
| F-3 | Suppliers earn no interest; pool accounting underflows | High | Share-based supply that accrues interest |
| F-4 | Native ETH collateral is unliquidatable and lent out | Critical | One ERC-20 collateral per market, never lent |
| F-5 | `VaultFactory` wires the vault to the wrong contracts | Medium | No factory; validated constructor |
| F-6 | Open `BridgeManager.sendMessage`; the cross-chain path never connected | Critical | Cross-chain removed from the core |
| F-7 | Invariants that could not fail; analysis that did not block CI | Process | Invariants proven to fail; blocking Slither |

Severity uses the usual scale: **Critical** loses or locks user funds without an unusual
precondition; **High** loses value to users under ordinary conditions; **Medium** breaks a
path without direct loss.

## Scope

| Item | Value |
|---|---|
| Code reviewed | Branch [`v0-breadth-archive`](https://github.com/akoita/lendprint/tree/v0-breadth-archive/contracts/cross-chain/src) |
| Contracts | `CrossChainVaultBase.sol`, `CrossChainVault.sol`, `VaultFactory.sol`, `BridgeManager.sol` |
| Regression tests | [`test/regression/`](https://github.com/akoita/lendprint/tree/v0-breadth-archive/contracts/cross-chain/test/regression) on the same branch |
| Replacement | `contracts/cross-chain/src/lending/`, tests in `contracts/cross-chain/test/lending/` |
| Method | Manual review, one concrete scenario per flaw run in Foundry, Slither, stateful invariant testing, mutation testing of the new market |
| Out of scope | Services, frontend, escrow, identity and governance contracts; the oracle failure modes, which the oracle tests cover |

Line numbers below refer to that branch. The regression tests were removed with the old contracts. To run both sides of every finding:

```bash
git fetch origin v0-breadth-archive && git checkout FETCH_HEAD
git submodule update --init --recursive && cd contracts/cross-chain
forge test --match-path 'test/regression/*' -vv          # old code: each flaw reproduces
cd - && git checkout main && cd contracts/cross-chain
forge test --match-contract KnownFlawsFixed -vv          # new market: each property holds
```

## F-1. Borrow limit equals the liquidation threshold

**Severity:** High. **Where:** [`CrossChainVaultBase.sol` L513-L539](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/CrossChainVaultBase.sol#L513-L539) (`getHealthFactor`), used by `_borrow` (L277) and `liquidate` (L428).

One health factor gates both borrowing (allowed at ≥ 100) and liquidation (allowed below 100).
A position opened at the limit has no margin.

**Scenario.** 10 WETH at $2,000 backs a 12,800 USDC borrow, health factor exactly 100. WETH
moves 0.1% to $1,998, health becomes 99, and a liquidator seizes 3.36 WETH with a 5% bonus.

**Test:** [`test_KnownFlaw_BorrowAtLimitIsLiquidatableAfterTinyPriceMove`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/BorrowLimitEqualsLiquidationThreshold.t.sol#L12).

**Fix.** The market has `maxLtv` (80%) for borrowing and a strictly higher `liquidationLtv`
(86%) for liquidation; the constructor rejects `maxLtv >= liquidationLtv`. The same borrow
survives the 0.1% move and needs a ~7% drop to become liquidatable:
`test_Fixed_BorrowAtLimitSurvivesTinyPriceMove` in [`KnownFlawsFixed.t.sol`](../../../contracts/cross-chain/test/lending/KnownFlawsFixed.t.sol).

## F-2. Debt stored as a USD snapshot

**Severity:** Critical. **Where:** `_borrow` adds `convertTokenToUSD(token, amount)` to `positions[user].borrowed` ([L272-L273](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/CrossChainVaultBase.sol#L272-L273)); `repay` subtracts the value at repay time (L305-L310).

The health factor reads a USD figure frozen at borrow time. When the borrowed asset rises,
the real debt grows and the recorded one does not.

**Scenario.** 4,000 USDC of collateral backs a 1 WETH borrow at $2,000. WETH doubles: the
borrower owes $4,000 against $3,200 of weighted collateral, a true health of 64. The vault
reports 128, so the position cannot be liquidated and the loss falls on suppliers.

**Test:** [`test_KnownFlaw_DebtValueIgnoresPriceOfBorrowedAsset`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/DebtIsUsdSnapshot.t.sol#L12).

**Fix.** Debt is held as borrow shares of the loan token and valued through the oracle on
every check. In the reversed market the debt stays 1 WETH, is unhealthy once WETH doubles,
and is liquidated: `test_Fixed_DebtIsValuedAtCurrentPrice`.

## F-3. Suppliers earn no interest; pool accounting underflows

**Severity:** High. **Where:** `_accrueInterest` ([L377-L410](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/CrossChainVaultBase.sol#L377-L410)) and the liquidity check in `_borrow` (L254).

Interest is added to the borrower's debt and to `totalBorrowed`, but never to what suppliers
can withdraw. Two consequences follow.

| | Scenario | Test |
|---|---|---|
| F-3a | 10,000 USDC supplied at 50% utilisation for a year: the borrower pays 225 USDC of interest, the supplier's claim stays 10,000 | [`test_KnownFlaw_SuppliersEarnNoInterest`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/SupplierInterestAndLiquidityUnderflow.t.sol#L14) |
| F-3b | A fully borrowed pool accrues a year of interest, so `totalBorrowed > totalDeposited`; the next borrow panics on subtraction instead of reporting insufficient liquidity | [`test_KnownFlaw_AccruedInterestMakesBorrowUnderflow`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/SupplierInterestAndLiquidityUnderflow.t.sol#L45) |

**Fix.** Interest raises both `totalBorrowAssets` and `totalSupplyAssets`, so supply shares
appreciate. The supplier receives all interest paid (`test_Fixed_SuppliersEarnInterest`), and
borrow never exceeds supply (`test_Fixed_InterestNeverPushesBorrowAboveSupply`, and the
`DebtNeverExceedsSupply` invariant).

## F-4. Native ETH collateral is unliquidatable and lent out

**Severity:** Critical. **Where:** `liquidate` ([`CrossChainVaultBase.sol` L417-L465](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/CrossChainVaultBase.sol#L417-L465)) and `borrowETH` ([`CrossChainVault.sol` L449-L473](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/CrossChainVault.sol#L449-L473)).

| | Scenario | Test |
|---|---|---|
| F-4a | 1 ETH backs 1,000 USDC; ETH halves to health 64. `liquidate` only seizes supported ERC-20s, so the position cannot be liquidated | [`test_KnownFlaw_NativeEthCollateralCannotBeLiquidated`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/NativeEthCollateral.t.sol#L14) |
| F-4b | Alice posts 10 ETH as collateral. A borrower takes 1 ETH via `borrowETH`, paid from Alice's collateral. Alice owes nothing and cannot withdraw | [`test_KnownFlaw_BorrowEthLendsOtherUsersCollateral`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/NativeEthCollateral.t.sol#L52) |
| F-4c | A year after `borrowETH`, the loan closes for exactly the amount taken | [`test_KnownFlaw_BorrowEthChargesNoInterest`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/NativeEthCollateral.t.sol#L77) |

**Fix.** A market has one ERC-20 collateral token (WETH, wrapped at the edge) and one loan
token. Collateral is held in full and never lent; loans come only from supplied liquidity;
every borrow accrues interest. Tests: `test_Fixed_EthCollateralIsLiquidatable`,
`test_Fixed_CollateralIsNeverLentOut`, `test_Fixed_EveryBorrowAccruesInterest`, and the
`CollateralIsHeldInFull` invariant.

## F-5. `VaultFactory` wires the vault to the wrong contracts

**Severity:** Medium. **Where:** `deployVault` ([`VaultFactory.sol` L28](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/VaultFactory.sol#L28)).

The factory encodes `(bridgeManager, axelarGateway, ccipRouter, string[])`, but the vault's
constructor takes `(gateway, gasService, priceOracle, interestRateModel)`. The deploy does not
revert: the price oracle becomes the CCIP router and the rate model becomes `0x80`, the ABI
offset of the string array. Every price or rate call on such a vault fails.

**Test:** [`test_KnownFlaw_FactoryWiresVaultToWrongContracts`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/VaultFactoryConstructorMismatch.t.sol#L14).

**Fix.** There is no factory. The market's constructor takes a typed `Params` struct, rejects
zero addresses, equal tokens and inconsistent risk parameters, and stores exactly what it was
given: `test_Fixed_DeploymentWiresDeclaredParameters`.

## F-6. Open `BridgeManager.sendMessage`; the cross-chain path never connected

**Severity:** Critical. **Where:** `sendMessage` ([`BridgeManager.sol` L58](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/src/BridgeManager.sol#L58)).

The adapters accept calls only from the manager, but the manager's `sendMessage` has no access
control. Anyone can make the protocol's own adapter emit an arbitrary payload, such as a forged
"credit collateral" message, and the destination sees the protocol as the sender.

The cross-chain feature itself never worked end to end. The vault implemented inbound handlers
only and never sent a message, and the wiring script trusted the sibling vault while messages
arrive from the adapter.

**Test:** [`test_KnownFlaw_AnyoneCanSendBridgeMessages`](https://github.com/akoita/lendprint/blob/v0-breadth-archive/contracts/cross-chain/test/regression/BridgeManagerOpenSendMessage.t.sol#L18).

**Fix.** Cross-chain is out of the core: the market has no function that sends or receives a
message ([ADR](../architecture/ADR-CROSS-CHAIN-SCOPE.md)). The small CCIP example that remains
accepts messages only from the router and an allowlisted peer per chain, and only one
authorised address can send. Its `test_RevertWhen_StrangerSends` and wrong-sender, wrong-chain
and replay tests run on two Anvil chains in CI.

## F-7. Invariants that could not fail; analysis that did not block CI

**Severity:** Process. **Where:** `CrossChainVaultBase.invariant.t.sol`, the Certora spec and
the symbolic suite, `.github/workflows/ci.yml` on that branch.

| Problem | Evidence |
|---|---|
| Two invariants asserted `uint >= 0` (`invariant_NonNegativeReserves`, `invariant_ETHSolvency`) | Always true for an unsigned integer |
| None of the invariants caught F-2, F-3 or F-4 | The regression tests above reproduce them with the invariant suite green |
| A Certora spec and a "symbolic" suite were documented as verification | Neither ran in CI; `forge test` ran the symbolic file as ordinary tests |
| Slither ran with `continue-on-error`, and the contract test step piped through `tee` without `pipefail` | A failing contract test or a Slither finding left CI green |

**Fix.**

- Contract tests run with `pipefail`, so a failure fails the job.
- Seven stateful invariants run on the new market with fail-on-revert. Each was shown to fail
  when its matching bug was injected, for example "bad debt not charged to suppliers" failing
  `SupplyIsCashPlusDebt`.
- Slither is blocking on `src/lending/` at low severity and above; each accepted finding has a
  reason in `contracts/cross-chain/SLITHER_BASELINE.md`.
- The Certora spec, the symbolic suite and the tautological invariants are deleted, with the
  docs that claimed them. Halmos was tried and did not finish on the 512-bit `mulDiv`, so its
  properties became fuzz tests.
- A nightly workflow reruns the invariants at 1,024 runs and depth 250.

### Mutation testing of the new market

To check that the new tests would catch a bug, `LendingMarket.sol` was mutated one change at
a time and the lending suite run against each mutant (invariants at 16 runs x depth 50, fuzz
at 64 runs, to keep each mutant near 20 seconds). The runner is
`scripts/test/mutate_lending_market.py`; its docstring has the command.

| Run | Mutants | Did not compile | Killed | Survived | Score |
|---|---|---|---|---|---|
| First run | 131 | 14 | 98 | 19 | 83.8% |
| After adding three checks for real gaps | 131 | 14 | 102 | 15 | 87.2% |
| After the rounding-direction tests | 131 | 14 | 111 | 6 | 94.9% |

Operators: relational swaps, arithmetic swaps, rounding-direction swaps and statement deletion.
The three added checks cover an exact `liquidationLtv * incentive == 1` and a zero-bonus
market, a liquidation that tries to repay more than is owed, and the borrow totals after bad
debt is written off. They killed four mutants.

The 6 remaining survivors are equivalent mutants. The rounding-direction group below is closed.

| Group | Count | Why it survives |
|---|---|---|
| Rounding direction swapped (`toSharesUp` and `toSharesDown`, `toAssetsUp` and `toAssetsDown`) | 0 (was 9) | Each moved at most 1 wei, within the invariants' dust allowance. `RoundingDirection.t.sol` now asserts the exact result at all 13 conversion sites; the runner kills all 13 rounding mutants |
| `>` changed to `>=` at a boundary (liquidity check, repay cap, collateral cap, bad-debt trigger, `_floorSub`) | 5 | At equality both branches give the same result, so these are equivalent or near-equivalent |
| Initial `lastAccrual` assignment deleted | 1 | Equivalent: no interest accrues before the first borrow, whatever the start time |


## How the flaws got in, and what changed

The vault grew by features: stable rates, native ETH, two bridge vendors, a factory. Each was
added with unit tests for its happy path, and no test stated a property of the whole system,
such as "collateral is never lent" or "suppliers can withdraw what they are owed".

The rebuild changed the process, not only the code.

| Before | Now |
|---|---|
| Feature first, tests after | A failing test first: each flaw was reproduced before the new market was written |
| Invariants that pass by construction | An invariant counts only once an injected bug makes it fail |
| Analysis and verification reported, not enforced | Slither and contract tests block CI; unenforced claims were removed |
| One contract covering many assets, ETH and bridging | One isolated market per collateral and loan pair, single-chain |
| Debt and limits in USD snapshots | Shares of tokens, valued at the current oracle price |

## Limits of this review

- It is a self-review. The author of the new market also wrote this report and its tests.
- It covers the four contracts in scope. The oracle wrapper's failure modes are documented in
  [LENDING_CORE.md](../architecture/LENDING_CORE.md) and tested separately.
- The new market has not had an external audit either. Its remaining assumptions, such as no
  fee-on-transfer tokens, are listed in LENDING_CORE.md under "What is deliberately left out".
