---
name: contract-testing
description: |
  How to build and test the Solidity contracts (Foundry): the lending market's test pyramid
  (unit, fuzz, invariant), gas profiling, and where the DeFi primitives live. Use
  when changing any contract under contracts/, adding contract tests, or investigating a
  lending, oracle or liquidation behaviour.
  Do NOT use for Python service tests — see the writing-tests skill.
version: 1.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---
# Contract testing (Foundry)

The contracts are the **headliner** (see `README.md`): contract quality and test depth
matter more than anything else in the codebase. Treat them accordingly.

```bash
cd contracts/cross-chain
forge build
forge test                              # full suite
forge test --match-path '*invariant*'   # protocol invariants (handler-based, stateful)
forge test --match-path '*fuzz*'        # property tests
FOUNDRY_PROFILE=nightly forge test     # 1,024 invariant runs at depth 250, 10,000 fuzz runs
forge test --gas-report
```

First run in a fresh checkout: `git submodule update --init --recursive`.

## The pyramid (keep it intact — it's the differentiator)
| Layer | File |
|---|---|
| Unit | `test/lending/LendingMarket.t.sol`, `ChainlinkOracle.t.sol`, `test/examples/CreditMessenger.t.sol` |
| Fuzz | `testFuzz_*` in the same files, `SharesMath.t.sol` |
| Invariant | `test/lending/LendingMarket.invariant.t.sol`: 7 invariants, 256 runs x depth 100, fail-on-revert |
| Known flaws, inverted | `test/lending/KnownFlawsFixed.t.sol`: each flaw of the retired vault, asserted fixed (the old-code side is linked from the self-audit) |

**Any change to market accounting must keep the invariants green.** A new invariant must be
shown to fail when its matching bug is injected; an invariant that cannot fail is not one.
There is no symbolic suite: Halmos did not finish on OpenZeppelin's 512-bit `mulDiv`.
Slither is blocking; accepted findings live in `SLITHER_BASELINE.md`.

## Where the DeFi primitives live (`contracts/cross-chain/src/`)
- `lending/LendingMarket.sol` — supply, collateral, borrow, repay, liquidation, bad debt
- `lending/SharesMath.sol` — share and asset conversions with explicit rounding
- `lending/KinkRateModel.sol` — rate curve
- `lending/oracles/` — Chainlink reads with staleness, bounds and sequencer checks
- `examples/ccip/` — a small CCIP message-verification example, not part of the core

The retired vault, bridges and protocol adapters are on the `v0-breadth-archive` branch.

## ABI drift
`contracts/abi/LendingMarket.json` is the ABI other programs read.
`scripts/checks/check_abi_export.py` compares it with the build in `make check` and in CI.
If you change the market's external surface, refresh it
(`jq '.abi' contracts/out/LendingMarket.sol/LendingMarket.json > contracts/abi/LendingMarket.json`)
or the contract gate fails, by design.

## Useful invocations
```bash
forge test --gas-report -vvv
forge test --match-test "test_Deposit" -vvv
forge test --fuzz-runs 256          # deeper fuzzing than the default
```
