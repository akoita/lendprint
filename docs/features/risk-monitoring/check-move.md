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
| `vault.queued.<kind>` (vault) | at least ask; stop at `stop_at` | the alert from [`riskdesk queued`](queued-changes.md#read-by-check-move) |
| `market.liquidity` | ask above the share; stop for a borrow above free liquidity | `/checks/exit/available_liquidity` |
| `market.loss` (deposit) | ask above `max_loss_bps`, or with no quote | `/checks/exit/sales/<i>` |
| `position.health` (borrow) | stop below `min_health_factor` | `/documents/market/oracle/price`, `/documents/market/lltv` |
| `source.age` | ask on an old stored report | `/generated_at` |
| `source.unavailable` | stop: no report and no node, or a failed read | none |

For a vault, the guard reads the vault now, applies the mandate to its asset, and runs
the finding checks on each market the vault supplies, from that market's newest approved
report. A supplied market without a report needs a person. A vault needs an RPC URL.

## The deposit, simulated on a fork

With `simulate_scenarios` in the mandate (built-in scenario names), a deposit is also
made on a fork of the report's block before each scenario, and the stress runner applies
the scenario with the agent counted as a supplier. It runs on the
[`revm` engine](stress-runner.md#two-fork-engines) and needs an RPC URL. Each scenario
adds three checks:

| Check | Verdict | Measures |
|---|---|---|
| `simulation.loss` | stop above `max_loss_bps` | The deposit's share of bad debt, in bps of the deposit |
| `simulation.stuck_debt` | stop above `max_stuck_debt_bps` (default 1000) | Debt of positions the liquidator could not clear at a profit, in bps of supply |
| `simulation.exit` | ask below 10000 | What the deposit can withdraw right after, in bps of the deposit |

The answer carries the simulation: claim after, exit now, free liquidity, stuck debt and
the liquidator's sale slippage. `riskdesk simulate-move` runs it alone, from a node or a
recording:

```bash
uv run riskdesk simulate-move --chain-id 1 --market 0xbc99…84fe --amount 100000000000 \
  --block 26495642 --recording tests/snapshots/stress/1-26495642/recording.json \
  --scenario btc-december-2026 --mandate config/mandate.example.json
# stop  simulation.stuck_debt: btc-december-2026: 6279.47 bps of the market's supply is lent
#       to 6 positions the liquidator could not clear at a profit, above the mandate's 1000
```

That is the recorded incident: 100,000 USDC into cbBTC/USDC the day before the December
2026 fall. The deposit itself loses 17.73 bps and can still leave at once; the stop comes
from the 62.8% of supply lent to positions nobody could liquidate at a profit.

On a recording, the agent's own reads (its balance, allowance and position) were never
recorded; they answer empty and `unrecorded_reads` counts them (25 here). That is true of
an address that never held anything; a live node reads them.

## Backtest

On the five past incidents of the backtest, a week ahead, the guard said stop on 3 and
asked a person on the other 2, and stopped 2 of 50 healthy markets. That misses the
milestone's stop rule. Details, generated from stored documents:
[guard backtest](guard-backtest.md).

## What the guard does not catch

Do not rely on the guard for these. It reads structure that is on chain at the block; it
cannot see an event that has not happened yet.

- **A stolen key or a forged message.** The guard can report that one key holds a mint
  role, or that a price is the issuer's rate rather than a market price. It cannot know
  when that key is stolen or a message is forged, and both are true of many tokens that
  never fail. On the backtest, both misses are of this kind:
  - **Resolv USR, March 2026:** a compromised key minted about 80 million unbacked USR.
    A week ahead, the guard saw the cause (one address with no code holds a mint role on
    five contracts, and nothing on chain caps a mint) and asked a person. It did not stop.
  - **KelpDAO rsETH, April 2026:** a forged cross-chain message drained the bridge
    escrow, which had a single verifier. The guard saw only that the oracle reports the
    issuer's rate, and asked a person. It does not read bridge or messaging
    configuration, so the single verifier, public on chain at the time, was not seen.
- **Bridges and cross-chain messaging.** No check reads a bridge's verifier set or the
  supply a token has on other chains.
- **Off-chain backing.** What backs a token off chain, and an issuer's own process, are
  not read.
- **Anything after the move.** The verdict holds at the block it was read; it is not a
  watch. A position the guard let through can fail the next day.

These misses are reported as they are. The checks were not changed to fit the five
incidents.

## Limits

- The deposit loss limit without a simulation uses the report's sale quote.
- A borrow is not simulated.
- A vault's markets are judged from stored reports, not read live.
- Alerts are the change watch's outbox file; the guard does not run the watch.
- Vault V2 allocations are not read: a Vault V2 deposit needs a person.
