# Price: what is the price resting on?

For someone deciding whether to trust a lending market's price. The desk reads where the
price comes from and how its feeds have behaved, then states what can make that price
wrong or late while the market keeps lending and liquidating.

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk check-oracle market.json                             # offline
uv run riskdesk feed-history --chain-id 1 --market market.json --out histories/
uv run riskdesk check-liveness --histories histories/ market.json    # offline
```

Each `check-*` command prints its findings and exits 1 on a finding of medium severity
or worse. A report built with `riskdesk report` holds the same findings under the
question `price`: see [published reports](published-reports.md).

## How the answer is built

```mermaid
flowchart LR
    market[Market document:<br/>oracle, feeds, scale factor] --> source[Oracle source check]
    feeds[Feed histories:<br/>every update in the window] --> live[Feed liveness check]
    market --> live
    source --> findings[Findings under price]
    live --> findings
```

| Check | It asks | Worst findings | Rules |
|---|---|---|---|
| Oracle source | Is the price a traded price, an issuer's rate, a constant or a pool, and do the units add up? | A scale factor that does not match the decimals, a feed read backwards (critical); a constant price, a thin Pendle pool (high) | [Oracle rules](oracle-rules.md) |
| Feed liveness | Can the price stand still, then move in one step? | A feed more than a day old at the block, a gap of 48 hours or more (high) | [Liveness rules](liveness-rules.md) |

Both checks are pure: they read stored documents, with no network and no clock. Every
finding cites the fields it rests on, and each field cites the chain read it came from.

## What this cannot see

- **A price that is wrong at its source.** The desk classifies a feed from its
  description and reads its answers. It does not compare an answer with a market price
  elsewhere, so a feed that reports a bad number on time passes.
- **A feed that describes itself wrongly.** Classification reads descriptions. A feed
  with no description, or a misleading one, is `unknown` or wrongly classified.
- **Heartbeat and deviation settings.** They are not on chain. The desk measures the
  time between updates instead, and a feed that updated early on price moves looks
  faster than its heartbeat.
- **Holidays and overnight closures.** Market hours are inferred from weekends only.
- **History before an aggregator change.** Only the feed's current phase is read, and a
  busy feed is cut to its newest 5,000 updates. The document says so.
- **The cost of moving a pool price.** For Pendle PT oracles the desk counts the pool's
  PT reserve; it does not model what moving the time-weighted price costs.
- **Oracles it does not know.** Anything that is not a Morpho Chainlink oracle or a
  named Pendle oracle is reported as `oracle.unknown_source`, not judged.
- **How much is at risk.** The check says the price can stand still or jump, not which
  positions that would hurt. The [stress runner](stress-runner.md) measures that for a
  market, on a fork.

The full lists are in the Limits sections of the two rule pages. How often these rules
caught past incidents, and missed them, is on the
[backtest scoreboard](backtest-scoreboard.md).
