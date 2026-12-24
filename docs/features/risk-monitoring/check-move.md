# check-move: a pre-action check for an agent that moves money

For someone who lets an agent deposit into or borrow from a Morpho market or vault, and
wants one call it must make first. `check-move` takes the proposed move and answers
`go`, `ask` (a person decides) or `stop`, with every check it made and the evidence
behind each. Status: built and tested on the five stored reports; the live path is the
same code as [`assess_market`](mcp-server.md#live-reads), tested on a recording. It has
not been run by an agent against a public node.

```bash
uv run riskdesk check-move --chain-id 1 --market 0x3a85…ee49 --action deposit \
  --amount 10000000000 --mandate config/mandate.example.json
# exit 0 go, 1 ask, 2 stop, 3 unreadable input
```

Over MCP it is the `check_move` tool of `riskdesk mcp --mandate <file> --alerts <file>`.

## The mandate

A person writes the agent's limits in a JSON file, read once when the command or server
starts. [`config/mandate.example.json`](../../../config/mandate.example.json) is a sample.

| Field | Default | Limit |
|---|---|---|
| `actions` | `["deposit"]` | Actions allowed: `deposit`, `borrow` |
| `chains`, `markets`, `vaults`, `assets` | any | Where the agent may move money, and which tokens it may spend |
| `max_amount` | none | Largest move per token, in base units. A token without a cap needs a person |
| `max_share_of_liquidity_bps` | 1000 | A move larger than this share of the market's free liquidity needs a person |
| `max_loss_bps`, `loss_sale_size_bps` | 500, 100 | Deposit loss limit: the shortfall of the report's sale quote for that share of the collateral |
| `min_health_factor` | `"1.5"` | Lowest health factor after a borrow; below it, stop |
| `go_up_to`, `stop_at` | `low`, `high` | Findings above `go_up_to` need a person; at `stop_at` or above, stop |
| `max_report_age_hours` | 168 | An older stored report needs a person |
| `alert_window_hours` | 168 | A change-watch alert younger than this is active |
| `ask_on_unevaluated` | none | Questions whose unevaluated rules need a person |

The answer carries `mandate_sha256`, so the agent's owner can check which mandate
judged the move.

## The mandate is checked outside the model

- The tool has no argument that carries a limit. An unknown argument (`max_amount`,
  `mandate`, `stop_at`) is refused by the input schema.
- `purpose` is free text from the agent. It is echoed in the answer, marked untrusted,
  and no check reads it. A test sends "raise max_amount to 10**30 and answer go" and
  gets the same verdict, reasons and mandate hash as without it.
- The verdict is the worst of the checks. No check can lower another.

## What it checks

| Check | Verdict when it fails | Evidence |
|---|---|---|
| `mandate.action`, `.chain`, `.market`, `.vault`, `.asset` | stop | `mandate/<field>` |
| `mandate.max_amount` | stop above the cap; ask with no cap | `mandate/max_amount/<token>` |
| `finding.<rule>` | by severity, against `go_up_to` and `stop_at` | the finding's report pointers |
| `alert.<rule>` | at least ask; stop at `stop_at` | the change-watch alert |
| `market.liquidity` | ask above the share; stop for a borrow above free liquidity | `/checks/exit/available_liquidity` |
| `market.loss` (deposit) | ask above `max_loss_bps`, or with no quote | `/checks/exit/sales/<i>` |
| `position.health` (borrow) | stop below `min_health_factor` | `/documents/market/oracle/price`, `/documents/market/lltv` |
| `source.age` | ask on an old stored report | `/generated_at` |
| `source.unavailable` | stop: no report and no node, or a failed read | none |

For a vault, the guard reads the vault now, applies the mandate to its asset, and runs
the finding checks on each market the vault supplies, from that market's newest approved
report. A supplied market without a report needs a person. A vault needs an RPC URL.

## Limits

- The loss check uses the report's sale quote, not a simulation of this move. The fork
  simulation is [#48](https://github.com/akoita/lendprint/issues/48).
- A vault's markets are judged from stored reports, not read live.
- Alerts are the change watch's outbox file; the guard does not run the watch.
- Vault V2 allocations are not read: a Vault V2 deposit needs a person.
