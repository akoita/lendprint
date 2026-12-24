# Risk desk

`riskdesk` is a read-only Python package and CLI that answers three questions about a
lending market, with the chain reads behind every answer. Status: `partial`. It covers
Morpho markets and vaults on Ethereum and Base, and five approved reports are stored and published on the
[report site](https://akoita.github.io/lendprint/).

| Question | Method page | Checks |
| --- | --- | --- |
| What is the price resting on? | [Price](risk-monitoring/price.md) | [Oracle source](risk-monitoring/oracle-rules.md), [feed liveness](risk-monitoring/liveness-rules.md) |
| Who can change it? | [Control](risk-monitoring/control.md) | [Collateral control](risk-monitoring/control-rules.md), [backing](risk-monitoring/backing-rules.md), [supply](risk-monitoring/supply-rules.md) |
| Can you get out? | [Exit](risk-monitoring/exit.md) | [Exit](risk-monitoring/exit-rules.md), [stress runner](risk-monitoring/stress-runner.md) |

Each method page ends with what the desk cannot see.

```mermaid
flowchart LR
    chain[Chain reads] --> docs[Documents with evidence]
    docs --> checks[Six offline checks]
    checks --> report[Market report]
    report --> approve[Approved by a person]
    approve --> site[Static site and JSON]
    approve --> mcp[MCP server]
    report --> explain[Analyst agent:<br/>wording only]
    report -. verify .-> chain
```

## What it does

- **Position health.** Health factor, maximum debt, liquidation price and the price drop
  left before liquidation, for one position at a given liquidation LTV.
- **Price shocks.** Applies a price shock to a set of positions and reports which become
  liquidatable (domain function; no CLI command yet).
- **Stress runner.** Forks a market at a block with Anvil, applies a price fall, a frozen
  feed or a liquidity cut, liquidates what pays and sells the collateral on Uniswap v3
  inside the fork. It reports debt repaid, bad debt, positions left unhealthy and why, and
  a vault's share of the loss. See the [stress runner](risk-monitoring/stress-runner.md)
  and its comparison with the December 2026 fall.
- **Historical VaR.** Value at risk from a price series, scaled by the square root of the
  horizon (domain function; no CLI command yet).
- **Feed checks.** Reads a Chainlink-style aggregator over JSON-RPC and records a finding
  when the answer is stale (`feed.stale`, high) or not positive (`feed.non_positive`,
  critical). Each finding carries its evidence: address, call, value and block.
- **Market configuration.** Reads a Morpho Blue market, a MetaMorpho vault or a Morpho
  Vault V2 (adapters, caps, timelocks, underlying markets) at one block
  into one versioned JSON schema: tokens and their controls, the oracle down to each feed,
  the interest rate model, LLTV, supply and borrow, and vault roles, caps and allocations.
  Every field cites the read it came from; an unknown pattern is `unknown`, never a guess.
- **Oracle source check.** Classifies each market's price source (market price, exchange
  rate, fixed, pool, composite or unknown) and flags fixed prices, exchange rates, implicit
  pegs, inverted feeds and decimals mismatches, offline. See [oracle rules](risk-monitoring/oracle-rules.md).
- **Feed liveness check.** Reads each feed's update history once, then checks offline for
  a stale price, a feed that stopped, a feed that follows market hours and a large move
  after a quiet period. See [liveness rules](risk-monitoring/liveness-rules.md).
- **Collateral control check.** Reads who can upgrade, administer, mint or freeze a
  market's collateral token and what kind of account each is (an address with no code, a
  Safe, a timelock), then flags offline what a single key controls. On request it also
  replays the token's role events, which finds roles with no getter and the keys behind
  a contract that can mint. See [control rules](risk-monitoring/control-rules.md).
- **Collateral backing check.** Walks from a market's collateral token down through
  principal tokens, vault shares and wrappers, then flags offline a chain that loops, is
  longer than 3 layers, depends on a bridge or holds deposits in the same market. See
  [backing rules](risk-monitoring/backing-rules.md).
- **Collateral supply check.** Reads the collateral token's mints and burns over the last
  24 hours, then flags offline a large single mint, a fast change in supply and a mint
  role that nothing on chain bounds. See [supply rules](risk-monitoring/supply-rules.md).
- **Exit check.** Flags offline a market with nothing left to withdraw, high utilization,
  a vault that supplies most of a market, and a small liquidation incentive. With a
  Uniswap v3 sale quote read once per market, it also says whether selling the seized
  collateral repays the debt, and up to what size, and flags a collateral that sells for
  less than the market lends against it while its oracle follows no market price. See
  [exit rules](risk-monitoring/exit-rules.md).
- **Backtest.** Runs every check on five past incidents, at blocks at least seven days
  before each, and on 50 markets with no known incident. The result, misses included, is
  the generated [backtest scoreboard](risk-monitoring/backtest-scoreboard.md). The same
  markets also judge the agent guard: [guard backtest](risk-monitoring/guard-backtest.md).
- **Verification.** `riskdesk verify` makes every chain read cited in a document again, at
  the document's block, and compares the answers. It exits 1 on any difference and lists
  it. See the [evidence format](risk-monitoring/evidence-format.md).
- **Reports and the site.** `riskdesk report` runs every check on one market's documents
  and writes one self-contained JSON report. A person approves it with `riskdesk approve`,
  and `make site` publishes the approved reports as static pages and a JSON tree. Five
  approved reports are stored under `reports/` and published on the
  [report site](https://akoita.github.io/lendprint/). See
  [published reports](risk-monitoring/published-reports.md).
- **Change watch.** `riskdesk watch` keeps each report as a snapshot, compares it with the
  one before and sends one alert per kind of change: a replaced oracle or feed, upgraded
  token code, a new role holder, a large move in supply or borrow, a new finding. A daily
  job ran when started by hand; its schedule has not started a run yet. See the [change watch](risk-monitoring/change-watch.md).
- **MCP server.** `riskdesk mcp` serves the approved reports to an agent: list markets,
  get a report, list findings by question and severity, and get the reads behind a claim
  with the request that repeats each. It is read-only, reads no chain and marks text that
  came from a chain as untrusted. See the [MCP server](risk-monitoring/mcp-server.md).
- **Analyst agent.** `riskdesk explain` asks a language model to word a report's findings.
  The model sees them with chain text masked, has no tool, and its answer is kept only if
  every number and address it states is in the items it cites. Measured on 11 stored
  cases. See the [analyst agent](risk-monitoring/analyst-agent.md).
- **Guardrails.** The desk holds no signing key, and its JSON-RPC client refuses every
  method that is not a listed read before sending it. A CI check keeps both true and
  keeps dependencies pinned. See the
  [threat model](../02_Architecture/security/THREAT_MODEL.md).
- **Findings.** Stored in SQLite; optionally appended to a JSON-lines outbox or posted to a
  webhook.

## Where it runs

| Runtime | State |
| --- | --- |
| Host | `uv run riskdesk` after `uv sync --locked` |
| Local stack | `docker compose run --rm riskdesk`, against the stack's Anvil chain |
| Public network | Reads Ethereum and Base over any JSON-RPC endpoint; holds no keys |

## How to test it

```bash
uv sync --locked
uv run pytest tests/unit tests/integration   # integration needs anvil and forge on PATH
E2E_LIVE=1 RISKDESK_RPC_URL_1=... RISKDESK_RPC_URL_8453=... uv run pytest tests/live
```

CI runs the unit and integration tests in the `Risk Desk` job, with coverage of
`src/riskdesk/`. The unit tests replay recorded chain state for 15 markets and 5 vaults. They
also regenerate the backtest scoreboard from its stored documents and fail when the
committed page differs. An integration test runs the stress runner on Anvil from a
recording and fails when a result differs from the stored one. The live tests read one
market per chain, fork an archive node for the stress runner, and run only by hand.

## Surfaces

| Surface | Where |
| --- | --- |
| CLI | `riskdesk market`, `vault`, `scan`, `check-oracle`, `feed-history`, `check-liveness`, `token-control`, `check-control`, `token-backing`, `check-backing`, `token-supply`, `check-supply`, `market-quote`, `check-exit`, `stress`, `backtest`, `verify`, `report`, `approve`, `explain`, `eval-analyst`, `site`, `mcp`, `check-move`, `simulate-move`, `queued`, `backtest-guard`, `schema`, `report-schema`, `health`, `feed`, `findings` |
| Schema | [`src/riskdesk/schema/market-config.schema.json`](../../src/riskdesk/schema/market-config.schema.json), [`market-report.schema.json`](../../src/riskdesk/schema/market-report.schema.json) |
| Package | `src/riskdesk/` ([README](../../src/riskdesk/README.md)) |
| Web app | none |
| Agent | [MCP server](risk-monitoring/mcp-server.md) (`riskdesk mcp`, read-only; live reads with an RPC URL); [`check-move`](risk-monitoring/check-move.md), a pre-action check against an agent's mandate; [`queued`](risk-monitoring/queued-changes.md), a vault's queued changes run on a fork; the CLI: `feed` and `check-oracle` exit 1 on a finding |

## Limits

- Morpho only; other protocols read as `unknown`. Vault V2 adapters other than the Morpho
  Market V1 and Morpho Vault V1 adapters read as `unknown`, and a Vault V2's allocators
  and sentinels cannot be listed from chain state.
- Feed heartbeat and deviation are not on chain, so they are always `unknown`. The reader
  measures the time between a feed's last five updates instead, where the feed serves
  round history.
- Pool liquidity is read for Pendle PT oracles only, and counts the pool's PT reserve.
- Positions are still passed to `health` by hand.
- The price shock on plain positions and VaR have no CLI command.
- The stress runner sells on Uniswap v3 only and has been run on one market. Against the
  December 2026 fall it named the positions that were liquidated but sold far less than
  real liquidators did.
- The backtest covers five incidents and one healthy set at one block. It measures the
  rules as they are; it does not prove them.
- Six rules were changed after the first backtest run, with its result in view. Only the
  first run tests the rules; the scoreboard shows both.

## Related

- [Lending market](lending-market.md)
- [Liquidations](liquidations.md)
