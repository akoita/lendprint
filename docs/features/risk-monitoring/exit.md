# Exit: can you get out?

For a lender or a risk reviewer deciding whether money in a market can leave it. The
desk reads what can be withdrawn now, who supplies the market, what a liquidator is
paid, and whether selling the seized collateral repays the debt.

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk scan --chain-id 1 --markets 50 --vaults 10 --out scan/
uv run riskdesk market-quote --chain-id 1 --out quotes/ \
  $(for f in scan/1/market-*.json; do echo --market "$f"; done)
uv run riskdesk check-exit --vaults scan/ --quotes quotes/ scan/1/market-*.json   # offline
```

`check-exit` prints its findings and exits 1 on a finding of medium severity or worse.
A report built with `riskdesk report` holds the same findings under the question `exit`:
see [published reports](published-reports.md).

## How the answer is built

```mermaid
flowchart LR
    market[Market document:<br/>supply, borrow, LLTV] --> check[Exit check]
    vaults[Vault documents:<br/>who supplies the market] --> check
    quote[Sale quote:<br/>collateral sold on Uniswap v3<br/>at three sizes] --> check
    check --> findings[Findings under exit]
    fork[Stress runner:<br/>shocks on a fork] -. measured, per market .-> report[Report]
    findings --> report
```

| It asks | Finding when | Severity |
|---|---|---|
| Can lenders withdraw now? | 99.9% or more of the supply is borrowed | high |
| Is the market close to that? | 95% or more is borrowed | medium |
| Does one vault hold most of it? | One vault supplies 50% or more | medium |
| Is a liquidator paid enough? | The incentive at the market's LLTV is under 1.5% | low |
| Does a sale repay the debt? | The smallest quoted sale returns less than the debt it repays | low |
| Does the collateral sell for less than the market lends against it? | The same sale returns less than LLTV times its oracle value, and the oracle follows no market price | high |

Thresholds, fixtures and counts on the 50 largest markets are in the
[exit rules](exit-rules.md). The [stress runner](stress-runner.md) goes further for one
market at a time: it applies a price fall on a fork, liquidates what pays and reports
the debt left unpaid.

## What this cannot see

- **Any venue but Uniswap v3.** Curve, Uniswap v4, Pendle pools, aggregators, private
  quotes and redeeming with the issuer are not read. A sale rule that fires describes
  that one venue; a liquidator may have a better one.
- **The next block.** Utilization and quotes are one block. Pool depth is thinnest in
  the sell-off where liquidations happen, and the check models neither the interest
  rate response nor how fast borrowers repay.
- **Lenders it was not given.** Concentration counts only the vaults whose documents
  the check reads, so a vault's share is a lower bound on concentration.
- **A liquidator's costs.** Gas, capital and the liquidator's own risk are not counted.
- **Bad debt already realised.** The check does not report it.
- **How people react.** In the stress runner nobody adds collateral, repays or
  withdraws during a fall, and collateral is sold on Uniswap v3 only. Against the
  December 2026 fall it named the positions that were liquidated but sold far less than
  real liquidators did, so its repaid amounts are a floor.
- **Other markets.** The stress runner has stored results for one market.

The full lists are in the Limits sections of the [exit rules](exit-rules.md) and the
[stress runner](stress-runner.md).
