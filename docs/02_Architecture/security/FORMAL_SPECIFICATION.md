# Lending market formal specification

For a reviewer who wants to know which properties of `LendingMarket` are proved, which
are only stated, and how to run the proofs. Measured on 2026-12-20 with Halmos 0.3.3
(yices 2.6.4) on a 4-core Linux machine.

```bash
uv sync --locked --only-group proofs
uv run --locked --no-sync python scripts/proofs/run.py              # 18 proofs, about 4 minutes
uv run --locked --no-sync python scripts/proofs/run.py --mutations  # and 16 mutants, about 12 minutes
```

Foundry must be on the `PATH`. The command prints one line per property and exits 1 when
a proof does not pass, a stated `check_` or `summary_` property was not run, or a mutant survives. If
the solver times out on a slower machine, raise `SOLVER_TIMEOUT` in the script.

The specification is Solidity, in `contracts/cross-chain/test/lending/proofs/`:
`LendingMarketSpec.t.sol` and `SharesMathSpec.t.sol`. The prefix of a function gives its
status:

| Prefix | Status |
|---|---|
| `check_` | Proved on the contract as compiled for deployment |
| `summary_` | Proved on the [proofs-only build](#the-proofs-only-build), where `mulDiv` returns any value |
| `open_` | Stated and not proved; the runner does not run it |

## Result

| Property | Status |
|---|---|
| Solvency: suppliers are owed no more than cash plus outstanding debt | Proved for all 8 entry points; for `liquidate` on the proofs-only build |
| Debt never exceeds supply | Proved for all 8 entry points; for `liquidate` on the proofs-only build |
| Every call moves only the amounts it states: tokens, totals, and the caller's shares or collateral | Proved for all 8 entry points; for `liquidate` on the proofs-only build |
| Bad debt is explicit: only `liquidate` changes `totalBadDebt` | Proved: the other 7 entry points leave it unchanged |
| Bad debt is explicit: suppliers lose exactly what `totalBadDebt` gains, and only when the borrower's collateral is gone | Proved on the proofs-only build |
| Rounding up and rounding down differ by at most one unit | Proved for all inputs |
| Rounding favours the market over a supply and withdraw round trip | Not proved |
| The debt allowed at the maximum LTV is within the debt allowed at the liquidation LTV | Proved for collateral values under 2^192; not proved above |
| No borrow or collateral withdrawal leaves a position that can be liquidated at once | Not proved |
| A healthy position cannot be liquidated | Not proved |

One property is bounded, and its row says so. Every other proved property holds for every
256-bit input and every state that satisfies the invariant, and a property that is not
proved has no partial result. A proof on the proofs-only build is weaker in one stated
way: see [the proofs-only build](#the-proofs-only-build). The properties that are not proved are covered by tests,
not by proof: see [what is not proved](#what-is-not-proved).

## How a proof works

```mermaid
flowchart LR
    any[Any storage of the market,<br/>its tokens, oracle and rate model] --> assume[Assume the invariant]
    assume --> call[One call, any caller,<br/>any arguments]
    call --> assert[Assert the invariant<br/>and the exact amounts moved]
```

Each proof is one inductive step. The invariant is `totalSupplyAssets <= cash +
totalBorrowAssets` and `totalBorrowAssets <= totalSupplyAssets`. It holds in the empty
market, so a property that every call preserves holds in every reachable state.

The proofs make these assumptions, and nothing else:

- **Tokens are honest.** `SpecToken` moves balances or reverts. Fee-on-transfer, rebasing
  and callback tokens are outside the specification.
- **Any oracle, any rate model.** The price and the rate are free values.
- **Interest is proved on its own.** `check_accrueInterest` covers any elapsed time; the
  other proofs start from a market whose interest is accrued to the current block, which
  is the state every entry point reaches after its first line.
- **Amounts are under 2^128** for cash and debt, so `cash + debt` cannot overflow inside
  the specification.
- **Fixed risk parameters:** maximum LTV 80%, liquidation LTV 86%, incentive 5%.

Repayment by shares is proved in two steps, because the solver does not finish them in
one query: `check_repayByShares` proves the exact post-state, and
`check_lemma_repaymentKeepsTheInvariant` proves that this post-state satisfies the
invariant.

## The proofs-only build

`liquidate` makes up to eleven `mulDiv` calls. On the deployed build Halmos explores the
paths of each 512-bit division and does not finish. The `proofs` profile in `foundry.toml`
compiles the same `src/` with one file swapped: `test/lending/proofs/summary/Math.sol`
replaces OpenZeppelin's `Math`, and its `mulDiv` returns a fresh free value on every call.

What a `summary_` proof shows, and what it does not:

- **It holds for the real `mulDiv`.** The property is proved whatever each call returns,
  and the real results are one such choice. The bookkeeping of `liquidate` is proved; the
  division is not looked at.
- **It says nothing that depends on the size of a result.** A property that needs "80% of
  a value is at most 86% of it" cannot be proved this way. The health properties are of
  that kind and stay open.
- **Reverts inside `mulDiv` are not modelled.** The real function reverts on a zero
  denominator and on a result over 256 bits. A proof covers every call that returns, so
  these reverts only remove cases.
- **The compiled code differs from the deployed code** in that one library. The weekly
  run proves the other seven entry points on the deployed build.

## Proved properties

Times are from one run; the whole proof run took 227 seconds of wall time.

| Proof | What it proves | Seconds | Mutant that makes it fail |
|---|---|---|---|
| `check_supply` | Invariant; supply and cash rise by `assets`; shares minted are credited | 5.88 | Supply total raised by one unit too many |
| `check_withdraw` | Invariant; supply and cash fall by what is paid; shares burned are debited | 12.21 | Supply total lowered by one unit too many |
| `check_supplyCollateral` | Invariant; collateral held and the position rise by `assets` | 0.45 | Position credited one unit too many |
| `check_withdrawCollateral` | Invariant; collateral held and the position fall by `assets` | 3.20 | Position not debited |
| `check_borrow` | Invariant; debt rises and cash falls by `assets`; shares added are booked | 50.04 | Debt total raised by one unit too many |
| `check_repayByAssets` | Invariant; debt falls by what is paid, or to zero; shares burned are debited | 1.91 | Debt lowered by one unit too many |
| `check_repayByShares` | The same post-state, without the invariant | 1.06 | Debt lowered by one unit too many |
| `check_lemma_repaymentKeepsTheInvariant` | That post-state satisfies the invariant | 0.65 | None: pure arithmetic, no contract line |
| `check_accrueInterest` | Invariant; interest is added to debt and supply alike; nothing else moves | 0.16 | Interest not added to supply |
| `check_sharesUpIsDownOrOneMore` | `toSharesUp` is `toSharesDown` or one more | 0.14 | Rounds down and adds 2 |
| `check_assetsUpIsDownOrOneMore` | `toAssetsUp` is `toAssetsDown` or one more | 0.13 | Rounds down and adds 2 |
| `check_maxDebtAtMaxLtvIsWithinLiquidationLtv` | 80% of a collateral value under 2^192 is at most 86% of it, both through `mulDiv` | 32.74 | None: pure arithmetic, no contract line |
| `summary_liquidate_keepsTheInvariant` | `liquidate` keeps the invariant | 54.31 | Write-off not taken from supply |
| `summary_liquidate_cashRisesByTheRepayment` | Cash rises by exactly what the liquidator repays | 5.78 | One unit too many pulled from the liquidator |
| `summary_liquidate_debtFallsByRepaymentAndBadDebt` | Debt falls by the repayment plus the write-off, or to zero | 5.02 | Debt lowered by one unit too many |
| `summary_liquidate_suppliersLoseExactlyTheBadDebt` | Supply falls by exactly what `totalBadDebt` gains; no supply share moves | 4.85 | Write-off not added to `totalBadDebt` |
| `summary_liquidate_badDebtOnlyWhenCollateralIsGone` | A write-off happens only when no collateral is left, and clears the position | 5.14 | Write-off with collateral left |
| `summary_liquidate_sharesAndCollateralAreBooked` | Debt shares and seized collateral are booked on the position and the totals | 5.61 | Seized collateral not taken off the position |

Every market proof except the lemma and the `summary_` proofs also asserts that `totalBadDebt` and the side of the market
it does not touch are unchanged.

### Ruling out vacuous proofs

A proof from "any state that satisfies the invariant" would hold trivially if no such
state let the call succeed. Two checks rule that out.

- **Witnesses.** `LendingMarketSpecWitness` runs each market property once on a concrete
  market under `forge test`: 14 tests, in the pull-request suite.
- **Mutants.** `run.py --mutations` changes one contract line per property and requires
  the property to fail. All 16 mutants were killed; the proofs and mutants together took
  701 seconds.

The 8 mutants of the `check_` market properties are killed by the property's witness. The
2 share math mutants and the 6 `liquidate` mutants are killed by Halmos, which finds a
counterexample quickly when `mulDiv` is not in the way. On the deployed build Halmos proves the market properties but is slow to find a mutant's
counterexample through `mulDiv`: in a trial it found 4 of 6 within a 120-second solver
timeout, at several minutes each, and timed out on the `supply` and `borrow` mutants.

## What is not proved

| Stated property | Why it is not proved | What covers it instead |
|---|---|---|
| `liquidate` on the deployed build | `liquidate` makes up to eleven `mulDiv` calls and each one branches; Halmos was still exploring paths of one equation after 9 minutes. Proved on the proofs-only build instead | `invariant_SupplyIsCashPlusDebt`, `invariant_SharePriceOnlyFallsThroughBadDebt` and the liquidation tests in `LendingMarket.t.sol` |
| `open_borrowLeavesThePositionHealthy`, `open_withdrawCollateralLeavesThePositionHealthy`, `open_aHealthyPositionCannotBeLiquidated` | Each compares two `mulDiv` results; no answer within 2 minutes | `invariant_OnlyUnhealthyPositionsAreLiquidated`, `RoundingDirection.t.sol` |
| `open_maxDebtAtMaxLtvIsWithinLiquidationLtvForAnyValue` | Above 2^192 the product takes the 512-bit branch; no answer within 5 minutes from any of four solvers | As above |
| `open_supplyThenWithdrawNeverGains` | A product of two `mulDiv` results; the solver ran out of memory, also with inputs under 2^16 and, in 5 minutes, under 2^32 | `SharesMath.t.sol` fuzz tests, `invariant_WithdrawalsBoundedBySupplyPlusInterest` |

The common cause is OpenZeppelin's 512-bit `mulDiv`. The solver handles it when a result
is only moved around, and not when two results are compared or multiplied.

Three attempts on the health properties were measured and did not help:

- **Health against the maximum LTV.** Asserting, after `withdrawCollateral`, the contract's
  own comparison at 80% explored 83 paths and timed out after 265 seconds. With the bounded
  proof above it would have given "not liquidatable at once".
- **A longer branching timeout** (2 seconds in place of the default) did not cut the paths
  of `borrow` or `liquidate` enough to finish in 9 minutes.

- **A `mulDiv` that answers the same for the same arguments** on the proofs-only build
  (answers held in symbolic storage, zero for a zero factor). It proved
  `open_aHealthyPositionCannotBeLiquidated` in 2 seconds, but
  `summary_liquidate_keepsTheInvariant` then timed out, also with a 400-second solver
  timeout, and the two other health properties fail without "80% is at most 86%". The
  build keeps the fresh value per call.

To try an open property, with any timeout:

```bash
cd contracts/cross-chain
uv run --locked --no-sync halmos --forge-build-out ../out --match-contract 'Spec$' \
  --function 'open_borrowLeavesThePositionHealthy\(' --solver-timeout-assertion 600s
```

## Tool choice

A one-day trial, recorded here as the issue asked.

| Tool | Outcome |
|---|---|
| Halmos | Chosen. Free, runs locally and in CI, specifications are Solidity next to the tests, and the first inductive proof passed in 5 seconds |
| Certora Prover | Not tried. It needs an account key and a cloud service, which this repository does not have |
| A Lean pipeline | Not tried. It would mean modelling the contract by hand, beyond the one-week limit |

Yices is the solver. The others Halmos supports were measured on the open properties on
2026-12-20 and proved none of them:

| Solver | Two open share math properties | Open market properties |
|---|---|---|
| Z3 | Not run | No verdict on the first one in 15 minutes |
| Bitwuzla 0.8.1 | Both timed out at 300 seconds | The first health property was still exploring paths after 16 minutes |
| Bitwuzla, abstraction mode | Both timed out at 240 seconds | Not run |
| cvc5 1.2.1 | One timed out at 300 seconds; on the round trip the solver was killed | Not run |
| cvc5, integer mode | Both timed out at 240 seconds | Not run |

Halmos downloads Bitwuzla and cvc5 only when `HALMOS_ALLOW_DOWNLOAD=1` is set. The market
properties do not reach the solver that decides the assertion: the time goes into
exploring the paths of `mulDiv`, so another solver does not change the result.

## Where it runs

The weekly `Contracts deep run` workflow runs `run.py --mutations` after the invariant
suite, in the same job, and fails when a proof or a mutant does not behave as listed
here. Pull requests run only the 14 witnesses, with the other Foundry tests.
