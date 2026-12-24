# Strategy

For anyone choosing what to build, or reviewing whether a change fits. It turns
the [vision](VISION.md) into the principles and scope that decide each change.
The [roadmap](ROADMAP.md) orders the work. Business reasoning behind these
choices is kept outside this public repository (hard rule 10).

## Principles

| Principle | What it means for a change |
|---|---|
| **Verification over coverage** | A new check is worth less than a check whose every fact a stranger can re-run. Each finding keeps its evidence: chain, block, target, calldata, result |
| **Deterministic core, model at the edge** | Facts and rule results come from plain code with golden files. A model may word a finished report, or propose incidents, hypotheses and rules offline; it never produces a fact. A proposal counts only once deterministic code confirms it by backtest or simulation |
| **Prove it on real incidents** | Rules are judged by backtests on past incidents, with the false-positive rate and the misses published |
| **Depth before breadth** | One protocol and two chains, covered well, beat many covered thinly |
| **Honest status** | Hard rules 1 to 4 in [AGENTS.md](../../AGENTS.md): nothing presented as working that is a stub, a mock or unmeasured |
| **Cheap to run** | No standing cloud compute (hard rule 5). Everything runs on a laptop and in CI. The one cloud dependency is a serverless history warehouse, queried in batch under a hard cost cap; its snapshots run on a laptop, and every fact built on it stays verifiable by RPC |

## Scope

| In scope | Out of scope until the roadmap changes |
|---|---|
| Morpho markets and vaults | A second lending protocol |
| Ethereum and Base | Other chains, L2s and non-EVM runtimes |
| Python for the desk; Rust for the in-process fork simulation, where its speed is the point | A rewrite of the desk in another language |
| The three questions: price, control, exit | Tokenized real-world asset coverage |
| Read-only reads of public chain state; a proposed move run on a local fork, never broadcast | Transactions on a public chain, signing keys held by the desk or CI, an agent wallet |
| Approvals signed by the owner on their own machine, checkable by anyone | Signed attestations published on chain |
| A batch history warehouse of public chain events, with laptop snapshots | Streaming pipelines and standing services |
| CLI, JSON reports, a static site, an MCP server, a `verify` command; a pre-action check (`check-move`) that holds an agent to its own mandate | Payments rails on mainnet, onchain agent registries (ERC-8004), a newsletter or digest |
| An optional pay-per-check over x402 on test networks only (milestone I); the open-source tool stays free to self-host | x402 with mainnet keys, or any payment the desk holds |
| The lending contract as a test range, with formal proofs | New contract features, cross-chain contract work |
| One analyst agent behind deterministic checks; offline model help for research, confirmed by deterministic checks | Multi-agent frameworks; agents for reading, stress or monitoring |
| Statistical anomaly flags for a person's review | Ratings, default probabilities, price prediction; flags published as findings |

A technology, chain or protocol being popular is not a reason to add it.

## Deciding whether a change fits

A change is built when it passes **one** of two tests, and it stays inside the
principles above:

1. **Consistent:** it serves an open milestone in the [roadmap](ROADMAP.md), or
   it keeps the repository healthy (bug and security fixes, CI, dependency
   updates, documentation of what exists).
2. **Added value:** it is not on the roadmap, but it clearly strengthens the
   vision: it makes one of the three questions better answered, a fact easier
   to verify, or a finding more trustworthy. The pull request names that value.
   If the change widens the scope table, it updates this page or the roadmap in
   the same pull request, so the documents stay the source of truth.

```mermaid
flowchart TD
    Q[Proposed change] --> M{Serves an open milestone,<br/>or repository health?}
    M -- yes --> S{Within the principles<br/>and scope?}
    M -- no --> V{Clear added value<br/>to the vision?}
    V -- yes --> U[Build it, name the value,<br/>update scope or roadmap if widened]
    V -- no --> P[Do not build.<br/>Raise it with the owner as a proposal]
    S -- yes --> B[Build it. State the fit in the PR]
    S -- no --> V
```

Popularity is not added value. A chain, protocol or technology that is
trending, but does not improve an answer to price, control or exit, fails both
tests.
