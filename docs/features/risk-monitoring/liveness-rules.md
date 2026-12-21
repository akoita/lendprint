# Feed liveness rules

For an analyst reading a liveness report, or a contributor changing a rule. The check
answers: can this market's price stop moving while the market keeps lending and
liquidating?

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk feed-history --chain-id 1 --market market.json --out histories/
uv run riskdesk check-liveness --histories histories/ market.json   # exit 1 on medium or worse
```

`feed-history` is the only step that reads the chain. It reads each feed once and skips a
feed already in `histories/`; pass `--refresh` to read it again. `check-liveness` is pure:
it reads the market document and the cached histories, with no network and no clock. The
code is `src/riskdesk/checks/liveness.py`, and each rule's fixtures are in
`tests/unit/test_liveness_check.py`.

## How it works

```mermaid
flowchart LR
    feed[Feed on chain] -->|feed-history, once| cache[History document per feed]
    market[Market document] --> check[check-liveness, offline]
    cache --> check
    check --> S[what was measured per feed]
    check --> F[findings]
    check --> U[unevaluated]
```

A Chainlink aggregator keeps its past rounds in state. `feed-history` pins one block,
finds the first round inside the window by bisection, and reads every round up to the
latest with `getRoundData`, in JSON-RPC batches. No log scan and no archive node are
needed.

A history document holds:

| Field | Meaning |
|---|---|
| `block`, `block_timestamp` | The block every read was pinned to, and its time |
| `latest_round` | The round the market's oracle uses at that block |
| `rounds` | Every round updated in the window (default 30 days), oldest first: id, answer, time |
| `complete` | `false` when the series starts later than the window: the feed's current phase is younger, or the feed passed the cap of 5,000 rounds |
| `missing_rounds` | Round ids in the range that did not answer |

A feed that serves no round history (a Pyth port, a Pendle oracle) still gets a document.
Its `rounds` are `unknown` with the reads as evidence, and its latest round is enough for
the stale-price rule.

## Rule catalogue

Rule ids are stable: a published id never changes meaning.

| Rule | Severity | Fires when | Evaluated |
|---|---|---|---|
| `liveness.no_staleness_guard` | info | The oracle is a MorphoChainlinkOracle V1 or V2 with at least one feed. That contract uses each feed's latest answer and never checks its age | Needs a known oracle kind |
| `liveness.stale_price` | high | The feed's latest update is more than 90,000 seconds (a day plus one hour of grace) older than the block | Needs a history document for the feed, and an update time: a feed that answers an update time of zero states none and is unevaluated |
| `liveness.outage` | high | Two consecutive updates in the window are 48 hours or more apart | Needs round history |
| `liveness.update_gap` | medium | The longest wait between two consecutive updates is above 90,000 seconds and under 48 hours | Needs round history |
| `liveness.market_hours` | low | On every whole weekend read (Saturday 00:00 to Sunday 21:00 UTC), the feed waited 20 hours or more between updates, at least 3 times its median wait on other days | Needs round history covering two whole weekends |
| `liveness.jump_after_gap` | medium | The answer moved 2% or more in one update that came 20 hours or more after the previous one | Needs round history |

Thresholds are in `Limits` in the code. Each finding states the measured numbers, the
round ids they come from, and the block the history was read at. Evidence pointers that
start with `/history/<feed address>` point into that feed's history document; the others
point into the market document.

The report also lists, for each feed, what was measured: rounds read, time covered, age of
the latest update, and the longest and median wait.

## Fixtures

Each rule has one true positive and one true negative. Histories were recorded on
2026-12-20 at Ethereum block 26,669,095 (`tests/snapshots/feeds/`).

| Rule | True positive | True negative |
|---|---|---|
| `liveness.no_staleness_guard` | WBTC/USDC (MorphoChainlinkOracle V1) | cbBTC/USDT (custom oracle: not evaluated) |
| `liveness.stale_price` | PAXG/USDC: a recorded Pyth port last updated 202.5 days before the block | WBTC/USDC |
| `liveness.outage` | BTC / USD with 48 hours of rounds removed | BTC / USD as recorded |
| `liveness.update_gap` | BTC / USD with 26 hours of rounds removed | BTC / USD as recorded |
| `liveness.market_hours` | EUR / USD as recorded, served as the market's feed | BTC / USD, and USDC / USD (one update a day, weekends included) |
| `liveness.jump_after_gap` | BTC / USD stopped for 21 hours, then 2.00% higher | the same at 1.99% |

To re-record the histories:

```bash
RISKDESK_RPC_URL_1=<Ethereum RPC URL> uv run python -m tests.snapshots.record_feeds
```

## Results on the recorded feeds

- **PAXG/USDC** (`0x8eaf7b29...`, not listed by Morpho): one of its two Pyth ports last
  updated on 2026-05-31. The market prices gold at a value 202.5 days old.
- **EUR / USD** updated once a day on each of the 4 weekends read, against a median wait
  of 2.4 hours on other days.
- **BTC / USD** never waited more than 62 minutes in 16 days. **WBTC / BTC** and
  **USDC / USD** update once a day, every day.

## Limits

- Only the feed's current phase is read. After an aggregator change the series starts at
  the new phase, and the document says so with `complete: false`.
- A feed that updates more than 5,000 times in the window is cut to its newest 5,000
  rounds. On Base, ETH / USD reached the cap in about 15 days on 2026-12-20.
- Market hours are inferred from weekends only. Holidays and overnight closures are not
  modelled; a holiday stop on a weekday is reported as a gap or an outage.
- The check does not model the size of a position at risk, only that the price can stand
  still or move in one step.
- The history is read at the latest block, which can differ from the market document's
  block. Each feed in the report states the block its history came from.
- Public endpoints rate-limit bursts of batches. The client waits 1, 3 and 9 seconds on
  HTTP 429, then fails.
