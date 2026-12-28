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
| **E: Alive** | 2027-01-31 | A daily change watch with alerts on market configuration. A weekly refresh of the published reports, queued for approval. Batch approval that shows what changed. A weekly re-verification of the published reports, shown on the site. Each report's age and earlier blocks on the site | A published report is never more than a week old, a changed oracle or admin key raises an alert within a day, and the site shows when each report last re-executed | Done (2026-12-28). The watch, the refresh and the re-verification run on their schedules; no market has changed yet, so no alert has been sent outside tests |
| **F: Close the misses, on real history** | 2027-04-18 | A batch history warehouse of Morpho, oracle and role events on Ethereum and Base, with laptop snapshots and RPC reconciliation. About 20 past incidents in the backtest, extracted with model help and reviewed by a person. Bridge escrows found through holders; roles outside AccessControl and timelock proposers, with model-proposed candidates confirmed by simulation; proof-of-reserve feeds. A second sale venue. New indicators: market size against the liquidity behind its price, liquidation capacity under shock, exit availability history. Rule hit rates with intervals | The backtest runs on about 20 incidents with no archive RPC for history, each rule shows its hit rate with an interval, and the result is published whatever it is | Planned |
| **G: Trust you can check** | 2027-05-30 | Storage facts checked by proof against verified block headers, with local re-execution of calls. Approvals signed by the owner. On the site, an evidence drawer that re-runs a fact from the browser, oracle path and control maps, and each finding's history. Analyst explanations in published reports, after a person spot-checks the grades. About 15 published markets, Base included | A reader can re-run or check by proof any published fact without installing anything, and the share of proved facts is published | Planned |
| **H: Vaults** | 2027-07-25 | Vault reports: allocation-weighted exposure, cap headroom against price-source depth, who can act and how fast, vault-in-vault and overlap graphs, curator reaction times. Borrower concentration and loops. Alerts on queued timelock and vault changes, each simulated on a fork. Anomaly flags for review. A timeline with pending changes and a shock explorer on the site. The history tables released as open data | The largest vaults have published reports, and a queued cap, timelock or guardian change raises an alert with its simulated effect before it can execute | Planned |
| **I: Guard for agents that move money** | Not dated: built early, alongside E | The MCP server reads live chain state, not only stored reports. `check-move`: before an agent deposits or borrows, one call checks the move against the agent's own mandate and the market's findings, and answers go, ask a person, or stop, with evidence. The move simulated on a fork in-process (Rust on revm), with Anvil kept as the reference. An optional pay-per-check on a hosted endpoint over x402, testnet only. A backtest of the guard on past incidents | An agent gets a verdict it cannot talk its way out of, every finding in it re-runs against the chain, and the backtest shows the guard would have said stop before past incidents, misses counted | Open |

```mermaid
flowchart LR
    A["A: Coverage<br/>done"] --> B["B: Three questions<br/>done"]
    B --> C["C: Proof<br/>done"]
    C --> D["D: Open<br/>done"]
    D --> E["E: Alive<br/>done"]
    E --> F["F: Real history<br/>planned"]
    F --> G["G: Trust you can check<br/>planned"]
    G --> H["H: Vaults<br/>planned"]
    D --> I["I: Guard for agents<br/>open"]
```

## Milestone I and the order

Milestone I builds on the MCP server of D and the change watch of E. It does not
wait for F to H: its first issues read live state and check one proposed move, and
the backtest (#50) runs on the incidents the backtest already holds. Queued change
alerts (#41, in H) were built early for MetaMorpho vaults (`riskdesk queued`); the
guard does not read them yet.

## After milestone H

Being considered: an address-level position check, built on the same reports.
It widens the scope table, so it will be proposed as a strategy change first.
Work outside these milestones follows the "added value" test in the
[strategy](STRATEGY.md#deciding-whether-a-change-fits).
