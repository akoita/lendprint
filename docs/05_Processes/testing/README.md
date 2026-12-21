# Testing strategy

For a contributor deciding where a new test goes. Every fact is tested once, at the
lowest layer that can prove it.

```bash
cd contracts/cross-chain && forge test && cd -   # contract layers
uv sync --locked && uv run pytest               # risk desk; integration needs anvil and forge
make check                                      # what CI runs for the files you changed
```

Expected result: every test passes. A missing `anvil` or `forge` fails the integration
tests with the binary's name; nothing is skipped silently.

## Layers

```mermaid
flowchart LR
    G[Guards] --> C[Contract]
    C --> U[Risk desk unit]
    U --> I[Integration on Anvil]
    I --> L[Live, by hand]
```

| Layer | Proves | Where | Real dependencies | Runs |
|---|---|---|---|---|
| Guards | The suite and the repository are honest: no bare sleeps, no live URLs, no cloud config, guardrails hold | `tests/guards/`, `scripts/checks/` | none | every pull request |
| Contract | Accounting, access control, fuzzed rounding, stateful invariants, the original vault's flaws shown fixed, the CCIP example on two forks | `contracts/cross-chain/test/` | EVM in Foundry | every pull request touching contracts |
| Proofs | Properties of the lending market, machine-checked | `contracts/cross-chain/test/lending/proofs/` | Halmos | weekly deep run |
| Risk desk unit | Rules on plain values, readers replayed from recorded chain state, generated pages byte for byte | `tests/unit/`, `tests/snapshots/` | none | every pull request touching the desk |
| Integration | Each adapter against the real thing: feeds, verify and the read-only client on Anvil, the stress runner on a fork built from a recording, the MCP server through the official client | `tests/integration/` | Anvil, Foundry | every pull request touching the desk |
| Live | One market per chain, a forked archive node, one model call | `tests/live/` | public RPC, archive RPC, a model key | by hand, with `E2E_LIVE=1`; skips loudly otherwise |

## Rules

1. **Build the world, don't find it.** A fresh chain, contracts deployed by the test,
   prices and time set by the test. No environment names or addresses from the outside.
2. **Deterministic.** Pinned blocks, recorded state, no wall-clock waits. The same input
   gives byte-identical output.
3. **One exact outcome per step.** No "accept any of", no printed warning in place of a
   failure.
4. **Public interfaces only.** Contract events and views, CLI output, report JSON. Never
   the database behind them.
5. **Real at the boundary under test, pure inside** (`AGENTS.md` hard rule 8).
6. **A skip in the pull request path is a failure**, except the live tests.

## Numbers instead of pass or fail

Three results are published as measured, and a test fails when the committed result
differs from a fresh run on the stored inputs:

- the [backtest scoreboard](../../features/risk-monitoring/backtest-scoreboard.md),
- the [stress runner](../../features/risk-monitoring/stress-runner.md) results,
- the [analyst agent](../../features/risk-monitoring/analyst-agent.md) evaluation,
  replayed from recorded model answers.

## CI

| Trigger | Runs |
|---|---|
| Every pull request | Guards and repository checks always; contract and risk desk suites for what changed |
| Weekly | Deep invariant profile and the proofs |
| By hand | Live tests |

How to write a test is in the `writing-tests` and `contract-testing` skills.
