# Stress runner

`riskdesk stress` replays a shock on a local fork of one Morpho market and reports what a
liquidator could and could not do. This page is for someone deciding how far to trust
those numbers. Status: `partial`. It is written for Ethereum and Base, sells on Uniswap v3 only, and has
been run on one Ethereum market.

## Two fork engines

The runner drives a fork through one small interface. Two engines implement it:

| Engine | What it is | Start | Use |
|---|---|---|---|
| `anvil` (default) | Foundry's Anvil, one process and port per scenario | about 1 s | The reference |
| `revm` | [`lendprint-sim`](../../../sim/), a Rust binary on [revm](https://github.com/bluealloy/revm), the EVM inside Foundry; commands over its standard input | milliseconds | Many scenarios, the guard's fork simulation |

```bash
make sim                                              # builds sim/target/release/lendprint-sim
uv run riskdesk stress --engine revm --replay tests/snapshots/stress/1-26495642/recording.json \
  --chain-id 1 --block 26495642 --market 0xbc99…84fe --out /tmp/stress
```

Both read the chain only through the local relay, which forwards read methods only.
`lendprint-sim` refuses any upstream other than `http://127.0.0.1:<port>`, and mines one
block per transaction, twelve seconds apart, as the Anvil fork does. One `revm` engine
serves every scenario of a run from a snapshot of the fork block, and keeps what it read
across snapshots.

- **Same results.** On the stored recording, `revm` makes all five stored Anvil results
  byte for byte, and a simulated deposit gives the same numbers on both. Both are tests
  in `tests/integration/test_revm_fork.py`.
- **Speed, measured on this repository's 4-core container** with the cbBTC/USDC
  recording and generated scenarios:

  | Run | Scenarios | A minute |
  |---|---|---|
  | Anvil, one fork per scenario | 200 | 18 |
  | `revm`, one engine | 400 | 205 to 214 (two runs) |
  | `revm`, `--workers 0` (four engines) | 2,000 | 997 |

- **Not at the target.** The target is thousands a minute on one machine. Four cores
  give about a thousand; each core adds about 250, so the target needs about eight
  cores. That is not measured. Most of a scenario's time is EVM work in the engine,
  the Uniswap quotes above all: about 415 quotes of 0.3 ms each per scenario.

### Several engines

`--workers N` shares the scenarios over N `revm` engines, each in its own process, all
reading through the one relay. `--workers 0` starts one per core. Every engine starts each
scenario from the same snapshot of the fork block, so the results are the same as with
one engine and come back in the order asked. A test runs the stored scenarios on three
engines and compares each result with the stored one. Anvil runs one engine.

```bash
uv run riskdesk stress --engine revm --workers 0 \
  --replay tests/snapshots/stress/1-26495642/recording.json \
  --chain-id 1 --block 26495642 --market 0xbc99…84fe --out /tmp/stress
```

## First results

One market: cbBTC/USDC on Ethereum, LLTV 86%, market id `0xbc99de6a…84fe`, forked at
block 26495642 (25 November 2026, the last block before the December 2026 fall). It held
4,188,825 USDC of supply, 2,928,089 USDC of debt and 24 open positions. The oracle read
60,253 USDC per cbBTC.

| Scenario | Unhealthy positions | Their debt (USDC) | Liquidations | Debt repaid (USDC) | cbBTC sold | Left unhealthy | Shortfall left (USDC) | Share of supply |
|---|---|---|---|---|---|---|---|---|
| `price-down-20` | 3 of 24 | 179,128 | 2 | 17,723 | 0.3838 | 3 | 0 | 0.00% |
| `price-down-50` | 16 of 24 | 2,915,233 | 2 | 595 | 0.0206 | 16 | 595,590 | 14.22% |
| `feed-frozen-48h` | 3 of 24 | 179,160 | 2 | 17,727 | 0.3839 | 3 | 0 | 0.00% |
| `exit-liquidity-cut` | 3 of 24 | 179,128 | 0 | 0 | 0.0000 | 3 | 0 | 0.00% |
| `btc-december-2026` | 7 of 24 | 2,695,003 | 2 | 1,846 | 0.0466 | 6 | 7,607 | 0.18% |

Steakhouse USDC, a vault that supplied 1,213,228 USDC (29% of the market), bears the same
share of each shortfall: 172,503 USDC in `price-down-50`, 2,203 USDC in
`btc-december-2026`, nothing in the other three.

Read the table this way:

- **Which positions become unhealthy is reliable.** It is Morpho's own arithmetic on the
  positions at the block.
- **How much gets liquidated is a floor, not a forecast.** The liquidator sells on
  Uniswap v3 only, and after the price move those pools hold little cbBTC demand. It never
  sold more than an eighth of a position above 1,000 USDC of debt.
- **The shortfall is what the collateral no longer covers at the new price**, whether or
  not anyone liquidates. It does not depend on the sale.

The results are in [`tests/snapshots/stress/1-26495642/`](../../../tests/snapshots/stress/1-26495642/),
one JSON file per scenario.

## Against the December 2026 fall

The oracle of this market fell 31.36% between the fork block and its lowest sampled point,
block 26564142 on 5 December 2026. `btc-december-2026` applies that fall in one step.

| | Runner | Chain, 25 November to 8 December 2026 |
|---|---|---|
| Borrowers unhealthy or liquidated | 7 | 2 liquidated |
| Both liquidated borrowers in the runner's set | yes | |
| Debt repaid by liquidators (USDC) | 1,846 | 136,971 |
| cbBTC seized | 0.0466 | 3.1366 |
| Bad debt realised | 0 | 0 |

Two differences explain the gap:

- **Borrowers react; the runner's do not.** The fall took nine days. Five of the seven
  positions the runner marks unhealthy were never liquidated on chain.
- **Real liquidators are not limited to Uniswap v3.** They repaid 74 times what the
  runner's liquidator could sell profitably. The runner's sale model is too pessimistic
  for cbBTC, and its "left unhealthy" count overstates what stays unliquidated.

The chain figures are the market's `Liquidate` events in blocks 26495643 to 26582042. The
low is sampled every 100 blocks around the lowest of 49 six-hour samples, so the true low
may be slightly lower.

## Run it

Prerequisites: `anvil` on PATH (Foundry, pinned in `.tool-versions`) and an archive node
for the chain.

```bash
RISKDESK_RPC_URL_1=<archive node> uv run riskdesk stress \
  0xbc99de6a88904cd0e69042ad6f266e63182801f030c636507c3caf590ffd84fe \
  --chain-id 1 --block 26495642 --out stress-results \
  --vault 0xbeef01735c132ada46aa9aa4c54623caa92a64cb \
  --pace 0.4 --record stress-results/recording.json
```

Expected: one line per scenario on stdout and one file per scenario,
`stress-results/1-26495642/stress-<market id>-<scenario>.json`. The command exits 0.

To repeat the run with no network, answer from the recording:

```bash
uv run riskdesk stress 0xbc99de6a88904cd0e69042ad6f266e63182801f030c636507c3caf590ffd84fe \
  --chain-id 1 --block 26495642 --out stress-results \
  --vault 0xbeef01735c132ada46aa9aa4c54623caa92a64cb \
  --replay tests/snapshots/stress/1-26495642/recording.json
```

| Option | Meaning |
|---|---|
| `--scenario` | A built-in name or a scenario file; repeatable. Default: the four standard scenarios |
| `--vault` | Report this vault's share of the loss; repeatable |
| `--pace` | Least seconds between two requests, for a rate-limited plan |
| `--record`, `--replay` | Save every answer of the node, or answer from a saved file |
| `--anvil` | Path of the `anvil` binary when it is not on PATH |

| Exit status | Meaning | What to do |
|---|---|---|
| 0 | Results written | |
| 2 | No RPC URL | Set `RISKDESK_RPC_URL_<chain id>`, or pass `--rpc` or `--replay` |
| 3 | The run failed or an input is unreadable | Read the message. `not in the recording` means the recording was made for another block, market, vault or scenario. HTTP 429 means the node rate-limits: raise `--pace` |

With `--record`, a failed run still saves what it read.

## What a run does

```mermaid
flowchart TD
  A[Archive node or recording] --> R[Local relay: reads only, cached]
  R --> F[Anvil fork at the block, one per scenario]
  B[Borrow events since the market was created] --> P[Positions that owe at the block]
  P --> L
  F --> S[Shock: oracle price, pool prices, optional wait, optional liquidity cut]
  S --> L[Liquidator: largest debt first]
  L --> Q{Sale on Uniswap v3 repays what it paid?}
  Q -- yes --> K[Keep the liquidation]
  Q -- no --> H[Undo it, try a half, a quarter, an eighth]
  H --> U[Left unhealthy, with the reason]
  K --> O[Result JSON]
  U --> O
```

1. **Positions.** The runner lists every address in the market's `Borrow` events and keeps
   those that owe at the block.
2. **Fork.** Anvil forks the block through a local relay. Each scenario gets a fresh fork.
3. **Shock.** The market's oracle is replaced by one that returns the new price. A second
   account sells collateral into each Uniswap v3 pool until the pool price has fallen as
   far, so nobody sells at the old price. A pool that refuses the swap is dropped.
4. **Liquidation.** For each unhealthy position, largest debt first, the liquidator calls
   Morpho's `liquidate`, then sells what it seized through the best direct pool or one hop.
   If the sale returns less than it repaid, the liquidation is undone and it tries a half,
   a quarter, then an eighth of the position.
5. **Result.** Amounts come from the fork: events, balances and storage. Only the
   shortfall of positions left unhealthy is computed: debt minus collateral value.

## Scenarios

A scenario is a JSON file. Its SHA-256, taken over its canonical form, is in every result.

| Field | Meaning |
|---|---|
| `name`, `description` | Identification |
| `price_change_bps` | Change of the collateral price, 0 to -9999. Applied to the oracle and the pools |
| `feed_frozen_hours` | Hours the oracle keeps its old price before the new one applies. Interest accrues; nobody can be liquidated meanwhile |
| `exit_liquidity_bps` | Active liquidity left in each pool the liquidator can use, in basis points. 10000 leaves it as it is |

Built in, in [`src/riskdesk/stress/scenarios/`](../../../src/riskdesk/stress/scenarios/):
`price-down-20`, `price-down-50`, `feed-frozen-48h` (20% fall after 48 hours),
`exit-liquidity-cut` (20% fall, 10% of the liquidity left) and `btc-december-2026`.

## The result file

| Field | Meaning |
|---|---|
| `fork_block`, `scenario.sha256` | What makes the run repeatable |
| `oracle_price_before`, `oracle_price_after` | Morpho's price, scaled by 1e36 |
| `pool_prices` | Each pool that buys the collateral, its price before and after, and `moved` |
| `totals` | Positions healthy, closed and left unhealthy; collateral liquidated; debt repaid; bad debt realised; shortfall left; both as basis points of supply; liquidator profit |
| `liquidations` | One entry per liquidation: borrower, part of the position, amounts from the `Liquidate` event, sale proceeds, route |
| `left_unhealthy` | Each position not fully liquidated: debt, collateral, shortfall and the reason |
| `vaults` | For each `--vault`: supplied before and after, and its share of realised and unrealised loss |

Amounts are in base units of their token, as strings.

## Safety

- The runner holds no key. The fork impersonates two addresses that nobody controls.
- Transactions go to the fork on 127.0.0.1 only.
- Anvil reads the chain through the relay, which forwards 13 read methods and refuses
  everything else, `eth_sendRawTransaction` included. A unit test checks this.
- Anvil 1.11 names the fork block by hash and reads the EVM's four system accounts on
  every mined block. The relay answers a hash it has seen as the block number. On a
  recording made before that, a system account reads as empty and is counted
  (`system_defaults`); a live node answers for real. The stored results are unchanged.

## Cost, measured

One fresh run of the five scenarios on the market above, 20 December 2026, on a metered
archive plan with `--pace 0.4`:

| Measure | Value |
|---|---|
| Wall time | 854 s |
| Requests to list borrowers | 229 |
| Requests from the forks | 1,014 |
| The same run from the recording | 23 s |

The first scenario pays for nearly all the fork requests: the relay answers repeats from
memory. Listing borrowers costs one `eth_getLogs` per 10,000 blocks since the market was
created, so an old market costs more.

## How it is checked

- **Repeatable.** An integration test runs all five scenarios on Anvil from the committed
  recording and fails unless each result equals the stored file byte for byte.
- **By hand.** [`hand-check-price-down-20.csv`](../../../tests/snapshots/stress/hand-check-price-down-20.csv)
  recomputes health and repayment for `price-down-20` with spreadsheet formulas. A unit
  test does the same for every stored result with exact fractions and none of the
  runner's code. Both agree with the runner within one base unit of collateral.
- **Live.** `tests/live/test_stress_live.py` forks a real archive node and compares with
  the stored result. It runs only with `E2E_LIVE=1`.

## Limits

- One sale venue, Uniswap v3, direct or one hop. See the comparison above for what that
  costs in accuracy.
- The liquidator stops selling into a pool once its price has halved, and it never splits
  a sale across routes.
- Borrowers and lenders do nothing during a scenario.
- Hub tokens keep their price: in a real fall of BTC, WETH moves too.
- The fall is one step. A slow fall with partial liquidations on the way is not modelled.
- A vault's loss is its share of the market's loss by supply. The vault's own
  accounting is not replayed.
- Results exist for one market. Nothing here says how other markets behave.
