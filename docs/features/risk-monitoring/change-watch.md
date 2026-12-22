# Change watch: what changed between two reports of a market

For someone who runs the desk and wants to hear when a covered market changes. The watch
keeps each report as a snapshot, compares it with the snapshot before it and sends one
alert per kind of change. Status: `partial`. The comparison, the snapshot store and the
alerts are built and tested. The daily job ran twice when started by hand; its schedule
has not started a run yet.

```bash
uv run riskdesk watch reports/1/<market id>/<block>.json --snapshots .riskdesk/snapshots
```

| Exit status | Meaning |
|---|---|
| 0 | Nothing new: no change, a first snapshot, or only alerts already sent or under the floor |
| 1 | At least one alert was sent. Each is in the JSON summary and on standard error |
| 3 | The run did not finish. That is sent as `watch.run_failed`, so silence never means "no change" |

The command reads no chain. Alerts go to `RISKDESK_OUTBOX` (a JSON-lines file) and
`RISKDESK_WEBHOOK_URL`, the same two places as the desk's other findings.

## How it works

```mermaid
flowchart LR
    R["Report at block N"] --> S["Snapshot store<br/>chain / market / block.json"]
    S --> P["Snapshot before N"]
    R --> C["Compare the watched facts"]
    P --> C
    C --> A["Alerts, one per kind of change"]
    A --> L{"In the ledger already?"}
    L -- yes --> X["Not sent again"]
    L -- no --> F{"At or above the floor?"}
    F -- yes --> N["Outbox and webhook"]
    F -- no --> K["Recorded, not sent"]
```

1. **Snapshot.** The report file is copied, unchanged, to
   `<snapshots>/<chain id>/<market id>/<block>.json`. A snapshot that exists is never
   rewritten: a different report for the same block stops the run.
2. **Compare.** The watch reads a fixed list of facts from both reports and compares them
   one by one. Lists are matched by role, not by position, so a reordered list is not a
   change.
3. **Alert.** Differences of one kind on one market make one alert. It states each fact
   before and after, the two blocks, and the JSON Pointer of the fact in both snapshots.
4. **Ledger.** Every alert is appended to `<snapshots>/alerts.jsonl` with whether it was
   sent. An alert already there is not sent again.

## What it watches

| Alert | Severity | Facts compared |
|---|---|---|
| `watch.oracle_replaced` | high | Oracle address, code hash and kind, whether the price is fixed, the vaults the oracle reads |
| `watch.feed_replaced` | high | Each feed's address by role, and the aggregator behind it |
| `watch.implementation_upgraded` | high | Code hash and proxy implementation of the collateral and the loan token |
| `watch.role_holder_changed` | high | Owner and proxy admin of both tokens. For the collateral, every role in the control document: account, kind, signer set, threshold, delay |
| `watch.token_paused` | high | The paused flag of both tokens |
| `watch.document_missing` | high | A control, backing, supply, quote or feed history document the earlier report had and this one has not |
| `watch.backing_changed` | medium | The collateral's backing layers and the bridges they name |
| `watch.fee_changed` | medium | The market's fee |
| `watch.supply_moved`, `watch.borrow_moved` | medium | Total supplied and borrowed, when they moved by more than `--move` (default 0.25, that is 25%) |
| `watch.token_supply_moved` | medium | The collateral token's total supply, same threshold |
| `watch.read_failed` | medium | A watched value the earlier report read and this one could not |
| `watch.finding_appeared` | the finding's own | A finding that is new, or whose severity changed |
| `watch.finding_cleared` | info | A finding that is gone |

`--min-severity` (default `medium`) is the floor: alerts under it are recorded in the
ledger and not sent. A cleared finding is `info`, so it is recorded only.

## Run it daily

`.github/workflows/watch.yml` does this once a day:

```mermaid
flowchart LR
    T["Daily trigger"] --> R["riskdesk refresh<br/>one draft per market"]
    B["Branch watch-snapshots"] --> W["riskdesk watch"]
    R --> W
    W --> B2["New snapshots and ledger<br/>pushed to watch-snapshots"]
    W -->|alert sent| I["One GitHub issue per alert"]
    R -->|a market not read| F["The job fails"]
```

Snapshots and the ledger of alerts live on the branch `watch-snapshots`, append-only, so
each issue links to the two snapshots it compared. The drafts are not stored under
`reports/`: only the weekly refresh proposes reports. The job starts only when the
repository variable `DAILY_WATCH` is `true`, and it needs the secret
`RISKDESK_ARCHIVE_RPC_URL_1`. Five markets cost about 4,300 requests a day.

By hand, produce a report per market with `riskdesk collect --report`, then pass the
reports to `riskdesk watch`. The checks run inside `report`, so a changed market gets
its checks again and an unchanged one costs only its reads.

```bash
export RISKDESK_OUTBOX=.riskdesk/alerts-outbox.jsonl
uv run riskdesk watch drafts/*.json --snapshots .riskdesk/snapshots --min-severity medium
```

`--issues DIR` writes one Markdown file per alert sent: a title line, then a body with
the change table. Text read from the chain stays inside code blocks.

If it fails: exit 3 names the file or the snapshot at fault on standard error. A report
for a block that already has a different snapshot is refused; read the market again at a
new block instead of replacing the snapshot.

## Limits

- **The schedule has not started a run yet.** Two runs started by hand, on 2026-12-21 and
  2026-12-22, read the five markets and kept snapshots at blocks 26679204 and 26685063.
  The second compared them and found no change, so no alert has been sent by the job yet.
- **The snapshots branch grows.** Five reports a day are about 2.5 MB before git's
  compression. Nothing prunes it.
- **Only what a report holds.** A vault's caps and allocations, and a market added to a
  vault, are in vault documents, which a market report does not embed. They are not
  watched.
- **Only the listed facts.** A change outside the table, such as a feed's heartbeat or a
  pool's depth, raises no alert unless it changes a finding.
- **Between two snapshots.** A value that changed and changed back between two runs is
  not seen.
- **Not proven on a live change.** The tests compare a stored report of a real market
  with copies edited to hold a known change. No pair of snapshots read from the chain a
  day apart has been compared yet.
- **Alerts are not signed.** The webhook receives JSON over HTTPS and nothing more.

## Test it

```bash
uv run pytest tests/unit/test_watch.py
```

The code is `src/riskdesk/watch.py`.
