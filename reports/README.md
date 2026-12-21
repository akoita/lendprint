# Reports

Market reports written by `riskdesk report`, one JSON file per market and block:
`reports/<chain id>/<market id>/<block>.json`.

A report here is a **draft** until a person approves it. `make site` publishes only
approved reports whose content did not change after approval; it names every file it
leaves out.

```bash
uv run riskdesk report <documents dir> <market id> --out reports/1/<market id>/<block>.json
uv run riskdesk approve reports/1/<market id>/<block>.json --reviewer "<your name>"
make site
```

Approve a report only after reading it. The format, the approval rule and the site layout
are in [published reports](../docs/features/risk-monitoring/published-reports.md).

## Stored reports

Five reports, approved by `akoita` on 21 December 2026: Ethereum block 26,675,140, the five largest listed Morpho markets by supply
on 21 December 2026. `riskdesk verify` matched all 3,145 reads they cite on that day.

| Market | Market id | Highest severity | Findings | Rules unevaluated |
|---|---|---|---|---|
| WBTC / USDC | `0x3a85e619…` | info | 2 | 4 |
| cbBTC / USDC | `0x64d65c9a…` | medium | 11 | 2 |
| PST / PYUSD | `0xb4977179…` | medium | 3 | 12 |
| kBTC / PYUSD | `0xe51f9aaa…` | medium | 6 | 6 |
| wstETH / USDT | `0xe7e9694b…` | info | 2 | 10 |
