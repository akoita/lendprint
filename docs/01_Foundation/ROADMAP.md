# Roadmap

For anyone picking the next piece of work or checking a change's fit. Each
milestone below has a GitHub milestone of the same title, holding its issues.
The [vision](VISION.md) and [strategy](STRATEGY.md) explain why this order.

Dates are estimates for part-time solo work. A change to this page changes
direction: say so in the pull request summary, so the owner sees it.

## Milestones

| Milestone | Target | Work | Done when | State |
|---|---|---|---|---|
| **A: Coverage that survives January** | 2027-01-24 | Discover markets without the retiring Morpho GraphQL API. Read pool liquidity and feed heartbeats. Read Morpho Vault V2 | The 50 largest markets and their vaults read with no API that is about to be removed | Done (2026-12-20) |
| **B: Three questions** | 2027-02-21 | Feed liveness and market hours. Collateral provenance and control, with a signer inventory. Exit: withdrawable liquidity and whether liquidation pays | Each question has a rule catalogue, golden files and a documented list of what it cannot see | Done (2026-12-20) |
| **C: Proof** | 2027-03-21 | Stress runner replaying shocks on forked state, including the December 2026 crash. Backtest scoreboard with a false-positive rate. Formal specification and machine-checked proofs for the lending market, time-boxed to one week | Past incidents and the December findings published with numbers, misses included | Done (2026-12-20) |
| **D: Open** | 2027-04-11 | Published reports as a static site and JSON. `riskdesk verify`. An MCP server. Agent guardrails and the desk's own threat model. One analyst agent with an eval set. Documentation rewrite. Retire the TypeScript SDK | A stranger can read a report, re-verify it, and query it from an agent | Done (2026-12-21). The repository is public and the [report site](https://akoita.github.io/lendprint/) is deployed |

```mermaid
flowchart LR
    A["A: Coverage<br/>done"] --> B["B: Three questions<br/>done"]
    B --> C["C: Proof<br/>done"]
    C --> D["D: Open<br/>built"]
    D -.-> L["Later: daily change watch"]
```

## After milestone D

A daily watch with alerts on market configuration changes waits until reports
have public readers. Nothing else is planned. Work outside these milestones follows the
"added value" test in the [strategy](STRATEGY.md#deciding-whether-a-change-fits).
