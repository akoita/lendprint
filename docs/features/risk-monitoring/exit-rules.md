# Exit rules

For an analyst reading an exit report, or a contributor changing a rule. The check
answers: can lenders leave this market now, does one vault hold most of it, is a
liquidator paid enough to clear bad positions, and does selling the seized collateral
repay the debt?

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk scan --chain-id 1 --markets 50 --vaults 10 --out scan/
uv run riskdesk market-quote --chain-id 1 --out quotes/ \
  $(for f in scan/1/market-*.json; do echo --market "$f"; done)
uv run riskdesk check-exit --vaults scan/ --quotes quotes/ scan/1/market-*.json   # exit 1 on medium or worse
```

`scan` and `market-quote` read the chain. `check-exit` is pure: it reads market
documents and, with `--vaults`, every `<chain id>/vault-*.json` under that directory,
and with `--quotes` the market's `<chain id>/quote-<market id>.json`, with no network.
One market document from `riskdesk market` works too. A quote already in `quotes/` is
not read again; `--refresh` reads it again. The code is `src/riskdesk/checks/exit.py` and
`src/riskdesk/adapters/market_quote.py`, and each rule's fixtures are in
`tests/unit/test_exit_check.py`.

## How it works

```mermaid
flowchart LR
    market[Market document] --> check[check-exit, offline]
    vaults[Vault documents, optional] --> check
    chain[(Uniswap v3 pools at one block)] --> quote[market-quote]
    quote --> cache[Sale quote document, optional]
    cache --> check
    check --> M[utilization, withdrawable liquidity, incentive, vault positions, sales]
    check --> F[findings]
    check --> U[unevaluated]
```

The check measures four things from the documents it is given.

| Measure | How |
|---|---|
| Utilization and withdrawable liquidity | Borrow over supply, and supply less borrow, at the market's block |
| Each vault's share of the supply | The vault's position in this market over the market's supply. MetaMorpho: its allocation. Vault V2: what its Morpho market adapters expect to hold |
| Liquidation incentive | Morpho Blue's formula: `min(1.15, 1 / (1 - 0.3 * (1 - LLTV)))`, less 1 |
| Whether a sale repays its debt | The quoted return of selling collateral, against the debt a liquidator repays to seize it: its oracle value over the incentive factor |

A lender in a Morpho market withdraws only what is not borrowed. At 100% utilization
nobody withdraws until a borrower repays or a new lender arrives, and a vault that lends
there is stuck with it.

## The sale quote

`market-quote` asks what selling the collateral for the loan token returns at one block.
It reads the market's borrow and its oracle's `price()` at that block, so a quote does
not depend on when the market document was read.

| Choice | Value |
|---|---|
| Venue | Uniswap v3 only, through its QuoterV2 contract |
| Sale sizes | Collateral worth 0.1%, 1% and 10% of the market's borrow at the oracle price |
| Routes | Every direct pool of the pair (fees 0.01%, 0.05%, 0.3%, 1%), and one hop through WETH, USDC, USDT or WBTC on Ethereum, and WETH, USDC or cbBTC on Base |
| Answer kept | The best return per size, with the pools used and the raw quoter answers |
| Cost | 31 to 113 requests per market, in 3 batches |

A liquidator who repays a debt `D` seizes collateral worth `D` times the incentive
factor at the oracle price. The sale repays the debt when it returns at least the
collateral's oracle value divided by that factor. At an LLTV of 86% the factor is 1.0438,
so a sale may be up to 4.2% below the oracle value.

Morpho does not store a market's total collateral, so sizes are shares of the borrow.
The collateral posted is worth at least the borrow divided by the LLTV.

## Rule catalogue

Rule ids are stable: a published id never changes meaning.

| Rule | Severity | Fires when | Evaluated |
|---|---|---|---|
| `exit.no_liquidity` | high | Utilization is 99.9% or more | Needs the market's supply and borrow |
| `exit.high_utilization` | medium | Utilization is 95% or more and under 99.9% | As above |
| `exit.vault_concentration` | medium | One supplied vault holds 50% or more of the market's supply. The finding states how much of that position can be withdrawn now | Needs at least one vault document on the market's chain |
| `exit.thin_liquidation_incentive` | low | The liquidation incentive at the market's LLTV is under 1.5% | Needs the LLTV. An idle market (LLTV 0) has no liquidation |
| `exit.sale_below_debt` | low | The smallest quoted sale, worth 0.1% of the borrow, returns less than the debt it repays | Needs a sale quote with at least one route that answered |
| `exit.sale_below_borrow_limit` | high | The oracle follows an exchange rate or a fixed price, and the smallest quoted sale returns less than LLTV times its oracle value: a borrower at the limit owes more than the collateral sells for | As above. A sale that returns under 1% of the oracle value is an empty route and leaves the rule unevaluated. An oracle that follows market prices never fires it |
| `exit.thin_sale_liquidity` | info | The smallest sale repays its debt and a larger one, up to 1% of the borrow, does not | As above |

The two sale rules judge one venue. A finding says that Uniswap v3 does not absorb the
sale, not that no liquidator can: that is why they are `low` and `info`. With no route
at all, both rules are unevaluated, never passed.

Thresholds are in `Limits` in the code. Each finding states the amounts in the loan
token and the block. Pointers that start with `/vault/<address>` point into that vault's
document; the others point into the market document. A vault document can be read at
another block than the market; the finding and the report name the vault's block.

The report also states utilization, withdrawable liquidity, the incentive in basis
points, and every supplied vault's position and share, largest first. With a quote it
lists every sale: the amount sold, its oracle value, the debt repaid, the return, the
shortfall in basis points and the pools used. Pointers that start with `/quote` point
into the sale quote document, and the finding names the quote's block.

## Fixtures

Each rule has one true positive and one true negative, on the recorded markets and vaults
(`tests/snapshots/morpho/`). Every recorded market also has a golden file,
`market-<id>.exit.json`, checked with the five recorded vaults and the market's recorded
sale quote (`tests/snapshots/quotes/`, Ethereum block 26,669,553 and Base block
72,774,152).

| Rule | True positive | True negative |
|---|---|---|
| `exit.no_liquidity` | PAXG/USDC: 100% used, nothing to withdraw | WBTC/USDC: 90.52% |
| `exit.high_utilization` | WBTC/USDC at a limit of 90% | WBTC/USDC at the stated 95% |
| `exit.vault_concentration` | kBTC/RLUSD: the Sentora RLUSD Main vault supplies 100.00%, and 9.81% of its position can be withdrawn | WBTC/USDC: Steakhouse USDC supplies 11.23% |
| `exit.thin_liquidation_incentive` | wstETH/WETH: LLTV 96.5%, incentive 1.06% | WBTC/USDC: LLTV 86%, incentive 4.38% |
| `exit.sale_below_debt` | PAXG/USDC: the oracle's scale factor is 10^12 too high, so the sale returns 99.99% less than the oracle value | WBTC/USDC: 0.18% below at 0.1% of the borrow |
| `exit.sale_below_borrow_limit` | sdeUSD/USDC at block 23665071, from the backtest documents: 68.82% below at 0.1% of the borrow, LLTV 91.5% | wstETH/WETH: an exchange-rate oracle and a sale at the oracle value |
| `exit.thin_sale_liquidity` | cbBTC/USDC: 0.68% below at 0.1% of the borrow, 7.80% below at 1%, incentive 4.38% | WBTC/USDC: 0.95% below at 1% |

No recorded market sits between 95% and 99.9% utilization, so that true positive lowers
the limit, as the table says. The Sentora vault was recorded at a later block than the
kBTC/RLUSD market; the finding names both blocks.

kBTC/RLUSD is the unevaluated case: kBTC has a pool into WBTC, and WBTC has none into
RLUSD. `tests/unit/test_market_quote.py` replays each recorded quote byte for byte and
covers the route choice on a hand-built chain.

To rewrite the golden files after a rule or snapshot change, then read the diff:

```bash
uv run python -m tests.snapshots.goldens
```

To record the quotes again at the latest block (the tests name what they hold), or to
rewrite them from their recordings with no network:

```bash
RISKDESK_RPC_URL_1=<url> RISKDESK_RPC_URL_8453=<url> uv run python -m tests.snapshots.record_quotes
uv run python -m tests.snapshots.record_quotes --replay
```

## Results

On 2026-12-20 `scan` read the 50 largest listed Ethereum markets and the 10 largest
vaults at block 26,669,454, with 0 read failures, and `check-exit` ran over them.

| Result | Markets |
|---|---|
| Utilization between 86% and 91% | 42 of 50 |
| `exit.no_liquidity` | 0 |
| `exit.high_utilization` | 1: fxSAVE/USDC at 98.45% |
| `exit.vault_concentration` | 18: one of the 10 vaults supplies half the market or more |
| of which the vault supplies 99% or more | 13 |
| `exit.thin_liquidation_incentive` | 3, all at an LLTV of 96.5% |

Concentration is the main result. On that day, 9 of the 10 largest vaults were Vault V2,
and many of the largest markets had one of them as nearly their only lender: the Sentora
RLUSD Main vault supplied all of four RLUSD markets, and the Paypal USD Main vault all of
four PYUSD markets. Such a vault cannot leave a market at 90% utilization, and the
market's lenders are one curator's decision.

`market-quote` then quoted the same 50 markets at block 26,669,543.

| Result | Markets |
|---|---|
| A Uniswap v3 route answered | 24 of 50 |
| of which a sale worth 1% of the borrow repays its debt | 15 |
| `exit.thin_sale_liquidity` | 3: FXRP/RLUSD, cbBTC/USDC and USDe/PYUSD |
| `exit.sale_below_debt` | 6 |
| No route: both sale rules unevaluated | 26 |

The 26 markets with no route hold principal tokens, vault shares and tokenised funds,
which do not trade on Uniswap v3. Four of the six `exit.sale_below_debt` findings come
from the loan token, not the collateral: the PYUSD, RLUSD and EURCV pools are small. The
other two are sUSDS/USDT and sUSDe/PYUSD, staked tokens that are unstaked with their
issuer, not sold.

A share can read slightly above 100%. The vault reports its position with interest
accrued to the block; the market's stored supply is as of its last update.

## Limits

- Utilization is one block. A market at 91% can reach 100% in the next block; the check
  does not model the interest rate response or how fast borrowers repay.
- Vault concentration sees only the vaults whose documents it is given. Direct lenders
  and unscanned vaults are not counted, so a share is a lower bound on concentration.
- A Vault V2 position is what its adapter expects to hold, as the adapter reports it.
- Sale quotes come from Uniswap v3 alone, with at most one hop. Curve, Uniswap v4,
  Pendle pools, aggregators, private quotes and redeeming the collateral with its issuer
  are not read. A sale rule that fires describes that venue; a liquidator may have a
  better one.
- A quote is one block. Pool depth moves, and it is thinnest in the sell-off where
  liquidations happen. Gas and the liquidator's own costs are not counted.
- A market price below an exchange-rate oracle leg (a discount) is not a rule of its
  own. Where a route exists, the shortfall of the smallest sale states it together with
  the pool fees; one venue is not enough to call the difference a discount.
- Sale sizes are shares of the borrow, not of the collateral posted, which Morpho does
  not store per market.
- Bad debt already realised in the market is not reported.
