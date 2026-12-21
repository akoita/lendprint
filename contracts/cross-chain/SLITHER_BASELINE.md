# Slither baseline

**Reader:** anyone whose pull request fails the `Contract Security` job, or who wants to know
which Slither findings were reviewed and accepted.

Slither runs in CI on every contract change and **fails the build on any finding of low
severity or above** (`fail_on: low` in `slither.config.json`). Run it locally:

```bash
cd contracts/cross-chain
uv run --project ../.. --locked --only-group slither slither .
```

Expected result: `0 result(s) found` and exit code 0.

## Scope

Slither analyses `src/lending/`, the new lending core. The original vault, adapters and bridge
code are excluded by `filter_paths` because that code was removed; Slither also fails to parse
several of them (`Missing params '_msgSender()'`), so it never analysed them properly.

## Accepted findings

Each accepted finding is suppressed where it occurs, so a new instance still fails the build.

| Detector | Where | Why it is accepted |
|---|---|---|
| `timestamp` (excluded) | Every function that accrues interest or checks feed age | Time is an input by design: interest accrual and price staleness. A few seconds of validator skew changes interest by a negligible amount and cannot make a stale price look fresh beyond `maxAge`. Slither also flags plain zero checks in these functions. |
| `incorrect-equality` (excluded) | Zero checks on shares, debt, elapsed time | The detector targets strict equality on token balances an attacker can change by donation. These compare internal accounting, which donations do not touch. |
| `divide-before-multiply` | `LendingMarket._compound` | Taylor series terms: each term is built from the previous one by design. Error is below 1 wei per 1e18. |
| `divide-before-multiply` | `KinkRateModel.borrowRate` | Utilisation is computed once as a 1e18 ratio, then scaled. Truncation is below 1e-18 of a rate. |
| `unused-return` | `ChainlinkFeed.read`, `ChainlinkFeed.checkSequencer` | Fields of `latestRoundData` that the checks do not need. |

## When Slither fails

1. Read the finding. If it is real, fix the code.
2. If it is a false positive, add `// slither-disable-next-line <detector> (<reason>)` on the
   line before it, and add a row above. A reviewer must agree with the reason.
