# Oracle source rules

For an analyst reading an oracle report, or a contributor changing a rule. The check
answers: where does this market's price come from, and can that source be wrong while the
market keeps lending?

```bash
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk check-oracle market.json            # exit 1 on a medium finding or worse
uv run riskdesk check-oracle --fail-on info *.json  # exit 1 on any finding
```

The check is pure. It reads one market configuration document and nothing else: no
network, no clock. The code is `src/riskdesk/checks/oracle.py`, and each rule's fixtures are in
`tests/unit/test_oracle_check.py`.

## How it works

```mermaid
flowchart LR
    doc[Market document] --> legs[Classify each leg]
    legs --> cls[Classify the oracle]
    legs --> walk[Walk the units from collateral to loan token]
    doc --> scale[Recompute SCALE_FACTOR]
    cls --> report[Report]
    walk --> report
    scale --> report
    report --> F[findings]
    report --> U[unevaluated]
```

A report has three parts:

| Part | Meaning |
|---|---|
| `classification` and `legs` | Where the price comes from, with the reason for each leg's category |
| `findings` | Rules that fired. Each has a rule id, a severity, the values it used, and `evidence`: JSON Pointers into the document |
| `unevaluated` | Rules that apply but cannot be decided from the document, and why. Never read these as passed |

## Classification

Each leg is a feed or an ERC-4626 conversion. Feeds are classified from their
`description()`. That is a heuristic, so each leg states its reason, and a leg it does not
recognise is `unknown`.

| Leg category | Recognised by |
|---|---|
| `exchange_rate` | Description says exchange rate, NAV, redemption, fundamental or conversion rate; every ERC-4626 leg |
| `pool_price` | Description names Pendle: a Pendle PT oracle prices from its pool's TWAP |
| `market_price` | A Chainlink proxy for a trading pair, or a description naming Pyth |
| `unknown` | Anything else, such as a custom AggregatorV3 that does not say how it prices |

The oracle is `fixed_price` when it has no feed and no vault, `unknown` when it is not a
MorphoChainlinkOracle V1 or V2 or has an `unknown` leg, the single category when all legs
share one, and `composite` otherwise.

## Rule catalogue

Rule ids are stable: a published id never changes meaning.

| Rule | Severity | Fires when | Evaluated |
|---|---|---|---|
| `oracle.fixed_price` | high | The oracle has no feed and no vault, so the price is a constant | Always |
| `oracle.exchange_rate` | medium | A leg reports an issuer's rate or a vault's share price, not a traded price | Always |
| `oracle.implicit_peg` | medium | Following the feeds, two different assets meet with no feed between them, so the oracle treats them as equal | Needs every feed to name its pair. A vault leg's side starts from the vault's asset |
| `oracle.pool_liquidity` | high | The Pendle pool behind a PT oracle holds PT worth less than 2 times the market's borrow, at the market's own price | Needs the pool read, the oracle price and the borrow, and the pool's PT as the market's collateral. A matured PT is not checked: its oracle no longer reads the pool |
| `oracle.heartbeat` | medium | A feed went more than 90,000 seconds (86,400 plus one hour of grace) between two of its last five updates, or states a heartbeat above 86,400 seconds | Needs round history: Chainlink proxies serve it; Pyth ports, Pendle oracles and custom feeds do not |
| `oracle.scale_mismatch` | critical | `SCALE_FACTOR` differs from `10^(36 + loan + quote feeds - collateral - base feeds)` decimals. A vault leg's side counts the vault asset's decimals, and the result is multiplied by quote sample / base sample | Needs every decimals value |
| `oracle.inverted_feed` | critical | The unit walk reaches a feed holding the asset the feed quotes into, so it runs backwards | As `oracle.implicit_peg` |
| `oracle.unknown_source` | info | The oracle or one of its legs is not recognised | Always |

Thresholds are in `Limits` in the code. Tokens a contract redeems one for one (today WETH
for ETH) do not count as a peg.

### How the unit walk works

The oracle multiplies the base feeds and divides by the quote feeds. The walk starts at the
collateral symbol and follows each base feed `A / B` from `A` to `B`. It does the same from
the loan symbol through the quote feeds. Then:

- Holding something other than `A` when a feed starts is an implicit peg.
- Holding `B` instead of `A` is an inverted feed.
- Two different ends are a peg between the two sides.

For example, cbBTC/USDC priced by BTC/USD alone gives two pegs: `cbBTC = BTC`, and
`USDC = USD`.

## Fixtures

Each rule has one true positive and one true negative, from recorded markets:

| Rule | True positive | True negative |
|---|---|---|
| `oracle.fixed_price` | USDe/DAI | WBTC/USDC |
| `oracle.exchange_rate` | wstETH/WETH (wstETH/stETH exchange rate) | WBTC/USDC |
| `oracle.implicit_peg` | cbBTC/USDC | WETH/USDC on Base |
| `oracle.pool_liquidity` | PT-reUSD (May 2027)/USDC | PT-USD3 (July 2027)/USDT |
| `oracle.heartbeat` | WBTC/USDC with heartbeat set to 86,401 s, or a measured gap of 90,001 s | the same at 86,400 s, or measured gaps of 86,472 s |
| `oracle.scale_mismatch` | PAXG/USDC (see below) | WBTC/USDC |
| `oracle.inverted_feed` | WBTC/USDC with the USDC feed described as `USD / USDC` | WBTC/USDC |
| `oracle.unknown_source` | cbBTC/USDT (custom oracle) | WBTC/USDC |

## Results on the recorded markets

The golden files `tests/snapshots/morpho/*/market-*.oracle.json` hold the reviewed answer
for each of the 15 recorded markets. After changing a rule, regenerate them and read the
diff before committing:

```bash
uv run python -m tests.snapshots.goldens
git diff tests/snapshots/morpho
```

Highlights of the review on the snapshots recorded on 2026-11-30:

- **PAXG/USDC on Ethereum** (`0x8eaf7b29...`): `SCALE_FACTOR` is 10^36 where the decimals
  call for 10^24, so the oracle values collateral 10^12 times too high. This market is not
  listed by Morpho.
- **cbBTC/USDC** on both chains and **kBTC/RLUSD** price a wrapped BTC as BTC.
- **wstETH/WETH** uses the wstETH/stETH exchange rate, so it treats one stETH as one WETH.
- **USDe/DAI** uses a fixed price.
- **PT-reUSD (May 2027)/USDC** (`0x3db97ef6...`, recorded 2026-12-20): the Pendle pool
  holds PT worth about 1.0 million USDC against a borrow of about 21.0 million USDC.
- **PT-USD3 (December 2026)/USDT** has matured, so its pool is not checked.

## Limits

- Pool liquidity counts the pool's PT reserve only. The SY reserve is in the document but
  is not valued, and the rule does not model the cost of moving the TWAP.
- Only Pendle oracles that name their market are read: the oracle itself, or the one a
  wrapper feed keeps in storage slot 0. PT feeds with no description are `unknown`.
- Update gaps are measured over five rounds. A feed that updated early on price moves
  shows gaps shorter than its heartbeat, so a pass is not proof of a short heartbeat.
- The rule does not compare the latest update with the block time. A feed that stopped
  updating is the feed liveness check's subject.
- A market with an ERC-4626 leg is checked from the vault's asset. If a feed on that side
  names no pair (for example "USPC NAV"), the unit-walk rules stay unevaluated.
- Classification reads descriptions. A feed that describes itself wrongly is classified
  wrongly; the leg's `reason` shows what was read.
- Feed liveness, measured from update history, is a separate check.

## Related

- [Risk desk](../risk-monitoring.md)
- [riskdesk README](../../../src/riskdesk/README.md)
