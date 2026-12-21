# Vision

For anyone deciding whether a change belongs in Lendprint. Read it with the
[strategy](STRATEGY.md), which says how the project gets there, and the
[roadmap](ROADMAP.md), which says what is built next. Every change is either consistent with these
documents or adds clear value to this vision ([AGENTS.md](../../AGENTS.md),
hard rule 11).

## The vision

**Lendprint is an open, evidence-first risk desk for onchain credit.** For
any lending market it answers three questions, with facts that a person or an
agent can re-execute:

| Question | What the desk checks |
|---|---|
| **Price:** what is the price resting on? | Oracle source class, fixed prices, bounds, heartbeat and liveness, market-hours gaps, exchange-rate legs that can hide a market discount, the pool liquidity behind a price |
| **Control:** who can change it? | Mint authority, admin keys, timelocks, permission modules, bridge verifier sets. For each privileged role: signer type and threshold |
| **Exit:** can you get out? | Utilization and withdrawable liquidity, vault concentration in a market, and whether liquidation still pays once DEX depth is compared with the bonus |

The desk reports **facts with evidence, not letter grades**. Every fact carries
the chain, block, contract and call it came from, so a reader can check it
without trusting the author.

## What it is not

- Not a protocol, a token or a product that holds funds. The desk is read-only
  and holds no signing keys.
- Not a rating agency. It states facts and the rules applied to them, and it
  publishes its misses.
- Not a multi-agent system. Deterministic code produces every fact; one analyst
  agent may only explain a finished report. Offline, a model may propose
  candidate incidents, hypotheses and rules. Only deterministic code, confirmed
  by a backtest or a simulation, becomes a rule or a fact.
- Not a black-box score. Statistical anomaly flags go to a person's review
  queue; they are never published as findings.

## Where the lending contract fits

The isolated lending market in `contracts/cross-chain/src/lending/` is the
desk's **test range**: a market whose design, flaws and proofs are fully known.
It demonstrates the contract side of the same risks the desk checks. It does
not grow new features.

```mermaid
flowchart LR
    C[Chain at a pinned block] --> R[Reader: deterministic]
    R --> F[Facts with evidence]
    F --> K[Checks: price, control, exit]
    K --> P[Report JSON]
    P --> V[verify: re-run every call]
    P --> W[Published reports]
    P --> A[Analyst agent: wording only]
```
