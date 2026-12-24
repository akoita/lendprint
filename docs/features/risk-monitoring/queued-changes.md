# Queued vault changes, run on a fork

For a depositor in a MetaMorpho vault, or an agent holding its shares. A curator cannot
raise a cap, lower the timelock, change the guardian or drop a market with money in it at
once: the change waits for the vault's timelock. That wait is the depositors' time to
leave. `riskdesk queued` finds every change waiting on a vault, makes each one on a fork
at the time it can run, reads the vault again, and says what would change.

Status: built and tested on a local deployment of the released Morpho Blue and MetaMorpho
V1.1 code, and on one past queued cap on Ethereum (both below).

```bash
uv run riskdesk queued 0x<vault> --chain-id 1 --markdown queued.md
# exit 0 nothing queued, 1 alerts, 2 no RPC URL, 3 the read failed
```

## What it reads

At one block, with the same reader as `riskdesk vault`:

| Change | Read from | Run on the fork as |
| --- | --- | --- |
| Lower timelock | `pendingTimelock()` | `acceptTimelock()`, by anyone |
| New guardian | `pendingGuardian()` | `acceptGuardian()`, by anyone |
| New or higher cap | `pendingCap(id)` of every market in the withdraw queue, and of every market named by a `SubmitCap` event in the last 30 days | `acceptCap(marketParams)`, by anyone |
| Market removal | `config(id).removableAt` of every market named by a `SubmitMarketRemoval` event in the last 30 days | the curator's `updateWithdrawQueue` without the market |

Each change runs alone from the same snapshot of the block, after time is moved to when
it can run, so each alert shows its own effect. The vault is then read again on the fork
and the two documents are compared fact by fact: timelock, guardian, total assets, both
queues, and each market's cap and supply.

## The alerts

| Rule | Severity | Says |
| --- | --- | --- |
| `queued.cap` | high when the market's report has a high finding, medium for a new market, low for a raise | the market, the new cap, and the market's high and medium findings from its approved report |
| `queued.timelock` | medium | the warning depositors would get from then on |
| `queued.guardian` | high when the new guardian is the zero address, otherwise medium | who could veto queued changes |
| `queued.removal` | high when money is left behind | how much of the vault's money the markets left in the queue still hold |

Every alert names when the change can run and the view calls that showed it. A change the
fork could not run still raises its alert, with the reason and no effect.

On MetaMorpho V1.1, removing a market that still holds money does not lower the vault's
reported total assets: the loss is kept in `lostAssets` and the share price does not move.
The alert compares what the markets in the queue hold before and after, so the loss shows,
and says that the share price hides it.

## Read by check-move

`--outbox alerts.jsonl` appends each alert as one JSON line, the same file format as the
change watch's outbox. `check-move --alerts alerts.jsonl` then judges a vault deposit with
them: each change queued on that vault adds a `vault.queued.<kind>` check. It asks a
person, and stops the move when the alert's severity reaches the mandate's `stop_at`.
Alerts older than the mandate's `alert_window_hours` (by the block they were read at) are
left out, so run `riskdesk queued` before each check.

```bash
uv run riskdesk queued 0x<vault> --chain-id 1 --outbox alerts.jsonl
uv run riskdesk check-move --chain-id 1 --vault 0x<vault> --action deposit \
  --amount 1000000 --mandate config/mandate.example.json --alerts alerts.jsonl
```

## Tested on

`tests/snapshots/queued/local-metamorpho-v1.1.rpc.json` records a local Anvil chain where
the released Morpho Blue and MetaMorpho V1.1 code was deployed, Morpho Blue at its
Ethereum address, and four changes were queued on a vault with a two-day timelock and
1000 tokens: a cap of 500 on a new market, the timelock lowered to one day, a new guardian,
and the removal of a market holding 300. The markets, tokens and amounts are made up.
`scripts/fixtures/queued-local.sh` rebuilds the recording, byte for byte.

On it, the four alerts come out with the right diffs, and the removal shows 3000 bps of
the money no longer reachable while the reported total assets stay at 1000
(`tests/integration/test_queued.py`).

### A past change on Ethereum

`tests/snapshots/queued/mainnet/` records one real case: on 2026-09-08 the Re7 WETH vault
(`0x78fc…94d0`) queued a cap of 10,000 WETH on a market it did not hold. At block
25931745, the block after, `riskdesk queued` raises one `queued.cap` alert: executable
from 2026-09-11, the market joins the withdraw queue, and the market has no report.
`tests/integration/test_queued_mainnet.py` replays it and compares the whole result.

```bash
uv run riskdesk queued 0x78fc2c2ed1a4cdb5402365934ae5648adad094d0 --chain-id 1 \
  --block 25931745 --scan-blocks 7200 \
  --replay tests/snapshots/queued/mainnet/1-25931745-0x78fc2c2ed1a4cdb5.rpc.json
```

`scripts/fixtures/record_queued_mainnet.py` found and recorded the case; it needs an
archive node in `RISKDESK_RPC_URL_1`. It is one cap on a market without a report. No
past timelock, guardian or removal case is recorded.

## Limits

- MetaMorpho V1.0 and V1.1 only. Vault V2 queues changes through `submit(bytes)` and
  `executableAt`, and is not read yet.
- A cap submitted more than 30 days before the block on a market not yet in the withdraw
  queue is missed (`--scan-blocks` widens the window).
- The market a new cap opens is judged from its approved report only. A market with no
  report is named as such; its checks are not run.
- A queued change on the vault's owner, fee or skim recipient is not timelocked in
  MetaMorpho and so is not here.
- The alerts go to standard output, a Markdown file and a JSON-lines outbox. They are
  not sent through the change watch's notifiers.
