# Published reports: the report file, approval and the site

For someone who writes, approves or consumes a market report. A report is one JSON file
per market and block. A person approves it, and `make site` turns the approved reports
into a static site and a JSON tree. Status: built and tested. Five approved
reports are stored under `reports/` and published at
<https://akoita.github.io/lendprint/>. `riskdesk mcp` serves the same reports to an agent
([MCP server](mcp-server.md)).

```bash
# 1 and 2. Read every document of the market at one block and build the draft.
export RISKDESK_RPC_URL_1="<archive node URL>"
uv run riskdesk collect <market id> --chain-id 1 --out documents/1 \
  --report "reports/1/<market id>/{block}.json"
# 3. A person reads it and approves it.
uv run riskdesk approve reports/1/<market id>/<block>.json --reviewer "<name>"
# 4. Build the site from every approved report.
make site            # writes site/; open site/index.html
```

| Command | Exit status |
|---|---|
| `collect` | 0 read (and the draft written with `--report`); 2 no RPC URL; 3 a read failed and nothing was written |
| `report` | 0 written; 3 no market document, or a document that does not parse |
| `approve` | 0 approved, or shown with `--dry-run`; 3 a file that is not a report, or no reviewer |
| `verify-reports` | 0 all verified; 1 a report differs; 2 unreadable input; 3 a report could not be verified |
| `site` | 0 written, drafts named on standard error; 3 a file under `reports/` is not a report |

`collect` reads the market, each feed's 14 days of updates, the collateral token's
control, backing and one-day supply documents, and a sale quote, all at one block. It
needs an archive node and makes about 850 requests for one market (853 for cbBTC / USDC,
measured). Set `RISKDESK_RPC_PACE=0.4` on a metered node. A read that fails stops the run
and writes no file: a draft never comes from a partial reading. To build a draft from
documents already on disk, including stress results, use
`uv run riskdesk report documents/1 <market id> --out <file>`, which is offline.

## How it flows

```mermaid
flowchart LR
    chain[Chain state at one block] -->|riskdesk collect| docs[Documents]
    docs -->|riskdesk report| draft[Draft report]
    draft -->|a person reads it| approve[riskdesk approve:<br/>reviewer, time, content hash]
    approve --> approved[Approved report in reports/]
    approved -->|make site| site[HTML pages and JSON tree]
    draft -. never .-> site
    changed[Approved, then edited] -. never .-> site
```

## The report file

One file holds everything about one market at one block. It validates against
[`src/riskdesk/schema/market-report.schema.json`](../../../src/riskdesk/schema/market-report.schema.json)
(`uv run riskdesk report-schema` prints it).

| Field | Meaning |
|---|---|
| `report_version` | Version of this format: `1.1.0`. A `1.0.0` file is still valid: `1.1.0` only added optional fields |
| `chain_id`, `block`, `market_id` | What was read and when |
| `generated_at` | When the report was built |
| `check_versions` | The rule set: each check's version |
| `severity` | The highest severity among the findings, or `none` |
| `findings` | Each rule that fired: question, check, rule, severity, subject, explanation, values, evidence |
| `unevaluated` | Each rule that applies but could not be decided, and why |
| `checks` | What each check reports besides findings: oracle classification, sale quotes, utilization |
| `stress` | Stress runner results for this market, when a run is stored |
| `documents` | The documents the readers wrote, unchanged: market, feed histories, control, backing, supply, quote |
| `disclaimer` | That this is automated analysis and not advice |
| `explanation` | A model's wording of the findings, or `null`. Never a source of findings: see the [analyst agent](analyst-agent.md) |
| `status`, `approval` | `draft`, or `approved` with the reviewer, the time, the content hash and the reviewer's edits to the explanation |

Each finding belongs to one of three questions:

| Question | Checks |
|---|---|
| `price` | Oracle source, feed liveness |
| `control` | Collateral control, backing, supply |
| `exit` | Exit liquidity and sale quotes |

**Evidence is a JSON Pointer into the same file.** `/documents/market/oracle/feeds/0`
resolves inside the report to the feed and the chain reads it cites. A consumer needs no
second file, and `riskdesk verify report.json` re-executes every read: see the
[evidence format](evidence-format.md).

## Approval

A report is a draft until `approve` records who read it. The approval stores a SHA-256 of
the report's content, everything except `status` and `approval`.

The site publishes a report only when all of these hold:

- `status` is `approved` and an approval is recorded.
- The content hash still equals the approved one.
- If the report has an explanation, every statement in it still passes the citation
  check.

So a draft cannot be published, and neither can a report edited after approval or one
whose `status` was set by hand. `tests/unit/test_site.py` builds a site from a draft, an
edited report and approved ones, and checks that the first two appear nowhere in it.

### Approving several reports

```bash
uv run riskdesk approve reports/1/*/<block>.json --dry-run          # read what changed
uv run riskdesk approve reports/1/*/<block>.json --reviewer "<name>"
```

Before approving, `approve` prints for each report what changed since the newest
approved report of the same market stored beside it: findings that appeared or cleared,
a replaced oracle or feed, a changed role holder, a large move. The comparison is the
[change watch](change-watch.md)'s. A report with no change says so in one line.
`--dry-run` prints and approves nothing. Each report still gets its own content hash.

The approval records what the reviewer typed as a name. It is not a signature: the
protection is that reports reach `main` only through a reviewed pull request.

## The site

`make site` writes plain HTML and JSON into `site/`. There is no server and no script.

| Path | Content |
|---|---|
| `index.html` | Every covered market with its current severity |
| `markets/<chain>-<market id>/index.html` | One market: the three questions, configuration, stress results, change history |
| `backtest/index.html` | The backtest scoreboard |
| `api/v1/index.json` | The list of markets, with the path of each report |
| `api/v1/markets/<chain>/<market id>.json` | The latest approved report of a market |
| `api/v1/markets/<chain>/<market id>/<block>.json` | Each approved report, by block |
| `api/v1/schema/market-report.schema.json` | The JSON Schema of a report |
| `api/v1/backtest.json` | The scoreboard as JSON |

Every page states the block, the generation time, the rule set and the disclaimer. The
change history of a market lists each approved report and which findings appeared or went
away since the one before, newest first.

A market page also states the block's time and its age when the site was built. Both
come from the block timestamp stored in the report, not from when the report was
written. The index shows the age for every market and marks a block older than 14 days
in words. A report with no document that records the block time says "Not recorded".
`api/v1/index.json` carries the same time as `block_time`.

Paths under `api/v1/` are stable. A change that breaks a consumer gets a new directory.

### Text from the chain

A token symbol or a feed description is written by whoever deployed the contract. The
site escapes every such string, links only inside itself and loads nothing from another
host. A test publishes a market whose symbol is a script tag and finds it only as text.

### Accessibility

| Check | How | Result |
|---|---|---|
| Structure on every page: language, viewport, one `h1`, heading order, table captions and header scopes, link text, links that resolve | `tests/unit/test_site.py`, every pull request | Passes |
| Contrast of every text colour on both backgrounds, light and dark | Same test, WCAG AA 4.5:1 | Passes |
| axe-core 4.14.1, WCAG 2.1 A and AA and best-practice rules, and no horizontal page scroll | Run by hand on 2026-12-21 on a trial site of five markets: 7 pages at 390 and 1280 pixels wide, light and dark | 28 page views, 0 violations |

The axe run needs a browser, so it is not in CI. To repeat it, load each page in a browser
with the axe extension, or script it with Playwright and `axe-core`.

## Publishing from CI

`.github/workflows/site.yml` builds the site and deploys it to GitHub Pages weekly or on a
manual run. It is **on**: the job runs only when the repository variable `PUBLISH_SITE`
is `true`. It reads committed files only, on `main` and on the branch `verification`,
with no chain access, no secret and no model call.

To turn it on in a fork, the owner:

1. Enables Pages for the repository with the source set to GitHub Actions.
2. Sets the repository variable `PUBLISH_SITE` to `true`.
3. Runs the `Site` workflow once by hand and opens the address it prints.

## Refreshing every week

```bash
export RISKDESK_RPC_URL_1="<archive node URL>"
uv run riskdesk refresh reports --documents documents
```

`refresh` reads every market that has a report under `reports/` again, at one block per
chain, and writes `reports/<chain>/<market>/<block>.json` as a draft. A market whose read
fails gets no draft and is named on standard error. A report already stored for that
block is never replaced. Exit status: 0 every market read, 1 some not read, 3 none read.

`.github/workflows/refresh.yml` runs it on Mondays and opens a pull request with the
drafts, then starts CI on that branch. Status: **running.** The first scheduled run,
on 2026-12-28, opened a pull request with five drafts. The job starts
only when the repository variable `REFRESH_REPORTS` is `true`, and it needs:

1. The repository secret `RISKDESK_ARCHIVE_RPC_URL_1`: an archive node URL for Ethereum.
2. The repository setting "Allow GitHub Actions to create and approve pull requests".

The workflow approves nothing. To publish a draft, read it, run `riskdesk approve` on
the pull request's branch, and merge.

## Verifying every week

```bash
uv run riskdesk verify-reports reports --out verification --pace 0.4
make site SITE_ARGS="--verification verification"
```

`verify-reports` re-executes every read of every approved report and writes one record
per report, `<out>/<chain>/<market>/<block>.json`. Each market page then states one of:

| Record | The page says |
|---|---|
| `verified` | Checked on a date: all reads gave the recorded answer |
| `different` | Checked on a date: how many reads or values differ from the report |
| `not_verified` | Not verified on a date: reads could not be made, so nothing is claimed |
| none, or a record of other content | Not checked against the chain since it was published |

A report that differs is shown as different, not removed. A record names the reads that
differ; failed reads are a count only, because a node's error text is not published.
Exit status: 0 all verified, 1 a report differs, 2 unreadable input, 3 a report could
not be verified. `api/v1/index.json` carries the record as `verification`.

The second job of `.github/workflows/refresh.yml` runs it on Mondays and pushes the
records to the branch `verification`, which the site workflow reads. Status: **running.**
The first scheduled run, on 2026-12-28, verified the ten approved reports: 6,256 reads
matched, none differed, none failed. It uses the same variable and secret as the refresh. Five reports cost
about 3,200 requests.

Run by hand on 2026-12-21 against a metered archive node at pace 0.4: the cbBTC / USDC
report gave `verified`, 750 of 750 reads, in 135 seconds. That node refuses a large batch
outright, so the client sends refused requests again two at a time.

## What it does not do

- **No report is approved by CI.** The weekly job writes drafts; approving stays with a person.
- **No web app.** Pages are documents. Sorting and filtering are left to consumers of the JSON.
- **Vault reports are not built.** A report covers one market.
- **Stress results are not re-run.** The report carries what the stress runner stored.
