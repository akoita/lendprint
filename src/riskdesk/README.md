# riskdesk

Read-only risk checks for lending markets. What it answers and what it cannot see: [the risk desk](../../docs/features/risk-monitoring.md).
For a contributor who needs to run it, test it or add a check.

## Run it

```bash
uv sync                                    # from the repository root
uv run riskdesk health --collateral 10 --debt 8600 --price 2000 --lltv 0.86
RISKDESK_RPC_URL=http://127.0.0.1:8545 uv run riskdesk feed <aggregator-address>
uv run riskdesk findings                   # recorded findings, newest first
```

### Read a market's configuration

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL> RISKDESK_RPC_URL_8453=<Base RPC URL>
uv run riskdesk market <market-id> --chain-id 1 [--block N] [--record rpc.json]
uv run riskdesk vault <vault-address> --chain-id 8453
uv run riskdesk scan --chain-id 1 --markets 50 --vaults 10 --out reports/
uv run riskdesk schema                     # the JSON Schema, also in src/riskdesk/schema/
```

`market` and `vault` print one JSON document ([schema](schema/market-config.schema.json))
read at one block. The same block gives the same bytes. Every field is an `Observed` value:

| Key | Meaning |
|---|---|
| `status` | `ok`, or `unknown` when the reader could not establish the value |
| `value` | The value; integers that can pass 2^53 are decimal strings |
| `reason` | Why it is unknown, or how a derived value was computed |
| `evidence` | Each read behind it: address, call or storage slot, arguments, raw answer or error |

What the reader recognises, and what it reports as `unknown` instead of guessing:

| Part | Recognised | Otherwise |
|---|---|---|
| Oracle | MorphoChainlinkOracle V1 and V2: feeds, ERC-4626 legs, fixed price | `unknown`, with every getter it tried |
| Feed | Chainlink proxy (`aggregator()` answers), other AggregatorV3 | `unknown`; heartbeat and deviation are always `unknown` (not on chain); update gaps are measured from the last five rounds where the feed serves history |
| Token | Symbol, decimals, owner, `paused()`, two blacklist getters, EIP-1967 and ZeppelinOS proxies | `not_detected` proxy or `unknown` control: absence is not proof |
| IRM | AdaptiveCurveIrm bound to this Morpho | `unknown` |
| Vault | MetaMorpho: roles, timelock, queues, caps, allocation per market | `unknown` |
| Vault V2 | Owner, curator, gates, fees, registry; each adapter with its caps; a timelock and its abdication for each of 17 curator functions | Allocators and sentinels are `unknown`: the vault keeps them in mappings with no list |
| Vault V2 adapter | Morpho Market V1 adapter (its markets, with the market and collateral caps) and Morpho Vault V1 adapter (the vault it deposits into) | `unknown`, with the reads that failed; its id, cap and assets are still read when they answer |

#### Discovery

`scan` picks the largest markets in two steps:

1. The Morpho REST API (`/v0/blue/markets`, `/v0/vaults-v1`, `/v0/vaults-v2`) lists the candidates: *listed*
   markets and indexed vaults. It returns identifiers only, no sizes.
2. The desk reads each candidate's size on chain at the scan block (`market()` or
   `totalAssets()`) and converts it to USD with a Chainlink feed for the loan token.

The API only chooses what to read; every value in a document comes from the chain. Unlisted
markets are left out because anyone can create one that looks large.

A loan token with no feed in `USD_FEEDS` (`src/riskdesk/adapters/morpho_discovery.py`) cannot be
ranked. The scan output counts those candidates per token under `discovery.unpriced_tokens`,
so a gap is visible. On 2026-12-20, 283 of 364 listed Ethereum markets and 83 of 99 on Base
were ranked. To cover a token, add its Chainlink USD feed to `USD_FEEDS`.

`RISKDESK_MORPHO_API` overrides the API base URL (default `https://blue-api.morpho.org/v0`).

#### RPC budget

Measured with `scan --markets 50 --vaults 10` against public RPC endpoints on 2026-12-20:

| Chain | Block | Markets | Vaults | Discovery requests | RPC requests | Per market | Per vault | Time |
|---|---|---|---|---|---|---|---|---|
| Ethereum (1) | 26,668,750 | 50 | 10 | 380 | 3,232 | 39 to 54, mean 45.0 | 30 to 100 | 175 s |
| Base (8453) | 72,725,804 | 50 | 10 | 131 | 2,677 | 27 to 51, mean 43.0 | 27 to 64 | 167 s |

Discovery costs one request per priced candidate plus three per priced token. It is included
in the total.

The table predates update-gap reads, which add up to four requests per feed, and Pendle
pool reads, which add up to eight per Pendle feed (recorded markets now take 28 to 68
requests).

A Vault V2 costs about 66 requests plus 9 per market behind its adapters. On 2026-12-20
the ten largest vaults took 62 to 159 requests each on Ethereum (nine are Vault V2) and 27
to 278 on Base.

Budget: 75 requests per market, 120 per MetaMorpho vault and 300 per Vault V2, so a
50-market, 10-vault run stays at or under 6,750 requests per chain, plus discovery. Requests are sequential, one JSON-RPC call each; there is no
batching or multicall yet. Of the 100 markets, 12 have an `unknown` oracle: 5 idle markets
with no collateral and no oracle, and 7 custom or EIP-1167-clone oracles.

### Check a market's oracle

```bash
uv run riskdesk check-oracle market.json [more.json ...] [--fail-on medium]
```

Reads market documents from `market` or `scan --out`, offline, and prints one report per
market: the oracle's classification, its legs, the findings, and the rules it could not
decide. The rules, their fixtures and the reviewed results are in
[oracle rules](../../docs/features/risk-monitoring/oracle-rules.md).

### Check a market's feeds for liveness

```bash
uv run riskdesk feed-history --chain-id 1 --market market.json --out histories/
uv run riskdesk check-liveness --histories histories/ market.json [--fail-on medium]
```

`feed-history` reads each feed's updates of the last 30 days once (`--days N` to change it)
and caches one document per feed; `check-liveness` then runs offline. It reports a stale
price, a feed that stopped, a feed that follows market hours, and a large move after a
quiet period. The rules and fixtures are in
[liveness rules](../../docs/features/risk-monitoring/liveness-rules.md). A daily feed costs
about 45 requests; BTC / USD over 30 days costs about 1,800, sent in batches of 500.

### Check who controls a market's collateral

```bash
uv run riskdesk token-control --chain-id 1 --market market.json --out controls/
uv run riskdesk check-control --controls controls/ market.json [--fail-on medium]
```

`token-control` reads the collateral token's proxy admin and roles once, follows each to
the account that controls it (an address with no code, a Safe, a timelock) and caches one
document per token; `check-control` then runs offline. It reports a token one key can
upgrade, administer, mint or freeze, an upgrade path with no delay, and a controlling Safe
with modules. The rules and fixtures are in
[control rules](../../docs/features/risk-monitoring/control-rules.md). A token costs 17 to 30
requests. `token-control --role-events` also replays the token's role events since its
deployment, which finds roles with no getter and the keys behind a contract that can
mint; it needs an archive node and one log request per 10,000 blocks.

### Check what backs a market's collateral

```bash
uv run riskdesk token-backing --chain-id 1 --market market.json --out backings/
uv run riskdesk check-backing --backings backings/ market.json [--fail-on medium]
```

`token-backing` walks down from the collateral token (principal token, vault share,
wrapper) to the asset where no getter answers, recording each layer's stated rate, the
bridges it names and, for a MetaMorpho vault, its markets. `check-backing` then runs
offline. It reports a chain that loops, a collateral backed by deposits in this same
market, more than 3 layers, a bridge dependency and a layer with no readable rate. The
rules and fixtures are in
[backing rules](../../docs/features/risk-monitoring/backing-rules.md). A token costs 16 to
66 requests.

### Check how the collateral's supply moved

```bash
uv run riskdesk token-supply --chain-id 1 --market market.json --out supplies/
uv run riskdesk check-supply --supplies supplies/ [--controls controls/] [--backings backings/] market.json
```

`token-supply` reads the collateral token's mints and burns of the last 24 hours
(`--hours N`) from its Transfer logs; `check-supply` then runs offline. It reports one
mint of 5% of supply or more, a net change of 10% or more, and, with the control and
backing caches, a mint role on a token that converts into nothing on chain. The rules and
fixtures are in [supply rules](../../docs/features/risk-monitoring/supply-rules.md). A token
costs about 10 requests on Ethereum.

### Check whether lenders can leave a market

```bash
uv run riskdesk market-quote --chain-id 1 --market market.json --out quotes/
uv run riskdesk check-exit [--vaults scan/] [--quotes quotes/] market.json [--fail-on medium]
```

`check-exit` is offline. It reports a market with nothing left to withdraw, one above
95% utilization, a vault that supplies half the market or more (with `--vaults`, a
`scan --out` directory), and a liquidation incentive under 1.5%.

`market-quote` asks Uniswap v3 what selling the collateral for the loan token returns,
for sales worth 0.1%, 1% and 10% of the borrow. With `--quotes`, `check-exit` reports a
sale that does not repay the debt a liquidator clears. A market with no Uniswap v3 route
is unevaluated. A market costs 31 to 113 requests. The rules and fixtures are in
[exit rules](../../docs/features/risk-monitoring/exit-rules.md).

### Stress runner

```bash
RISKDESK_RPC_URL_1=<archive node> uv run riskdesk stress <market id> \
  --chain-id 1 --block 26495642 --out stress-results --pace 0.4
```

`stress` forks the chain at `--block` with Anvil and applies each scenario on its own
fork: a 20% and a 50% price fall, a feed frozen for 48 hours, and a cut in exit liquidity.
A liquidator then liquidates what pays and sells the collateral on Uniswap v3 inside the
fork. Each scenario writes one JSON result with the fork block and the scenario's hash.
The fork reads through a local relay that refuses every write, so nothing reaches a real
network. `--record FILE` saves the node's answers and `--replay FILE` repeats the run
offline. It needs `anvil` on PATH and exits 0, 2 with no RPC URL, or 3 when the run
fails. Results, cost and limits are in the
[stress runner page](../../docs/features/risk-monitoring/stress-runner.md).

### Backtest

```bash
uv run riskdesk backtest tests/snapshots/backtest \
  --page docs/features/risk-monitoring/backtest-scoreboard.md
```

`backtest` is offline. It reads `cases.json` (five past incidents and 50 healthy markets,
each with a pinned block) and the documents stored beside it, runs the six checks, and
writes `scoreboard.json` and the
[scoreboard page](../../docs/features/risk-monitoring/backtest-scoreboard.md). The output is
the same on every run, and a unit test fails when the committed files differ.

`first-run.json` is the frozen result of the first run, with the rules as first written.
A rule changed since then must be listed under `changes` in `cases.json`: the scoreboard
shows both runs and each change, and a unit test fails when a rule's counts moved and the
rule is not listed.

To change a case, edit `cases.json`, then read the missing documents once:

```bash
RISKDESK_ARCHIVE_RPC_URL_1=... uv run python -m tests.snapshots.record_backtest
```

This needs an archive node, because the blocks are months old. The recorder keeps
documents already on disk, waits between requests, and never writes the endpoint URL. A
read that fails is skipped and shown on the scoreboard as not evaluated; run the command
again to retry it. `backtest` exits 3 when `cases.json` or a document is unreadable.

### Verify a document

```bash
RISKDESK_RPC_URL_1=<archive node> uv run riskdesk verify market.json controls/1/*.json
uv run riskdesk verify market.json --calls   # list each read with its calldata, offline
```

`verify` makes every chain read cited in the documents again, at each document's block,
and compares the answers. It exits 0 when all match, 1 when a read or a value differs
(each is listed), 2 for a file that is not JSON and 3 when a read could not be made. The
record format and what the command cannot show are in the
[evidence format page](../../docs/features/risk-monitoring/evidence-format.md).

### Build, approve and publish a report

```bash
uv run riskdesk collect <market id> --chain-id 1 --out documents/1 \
  --report "reports/1/<market id>/{block}.json"
uv run riskdesk approve reports/1/<market id>/<block>.json --reviewer "<name>"
make site                                    # site/ from the approved reports
```

`collect` reads every document of the market at one block from an archive node (about
850 requests) and, with `--report`, writes the draft. A read that fails exits 3 and writes
nothing. `report` does the second half alone, offline: it runs every check on the
documents in one directory and writes a draft with the documents inside it. `approve` prints what changed since the last approved report of the market, then records
the reviewer and a hash of the content. `site` publishes only approved, unchanged reports and names the files it leaves
out. `report` and `approve` exit 3 on unreadable input; `site` exits 3 when a file under
the reports directory is not a report. `riskdesk refresh reports --documents DIR` reads
every stored market again and writes a draft for each. `riskdesk verify-reports` checks
every approved report against the chain and keeps a record the site shows. See
[published reports](../../docs/features/risk-monitoring/published-reports.md).

### Watch a market for changes

```bash
uv run riskdesk watch reports/1/<market id>/<block>.json --snapshots .riskdesk/snapshots
```

`watch` is offline: it keeps each report as a snapshot and compares it with the snapshot
before it. It exits 1 when it sent an alert, 0 when nothing is new and 3 when the run
failed, which it also sends. Alerts go to `RISKDESK_OUTBOX` and `RISKDESK_WEBHOOK_URL`.
What it compares is on the
[change watch page](../../docs/features/risk-monitoring/change-watch.md).

### Add a model's explanation to a report

```bash
export RISKDESK_MODEL_API_KEY=<provider key>
uv run riskdesk explain reports/1/<market id>/<block>.json
```

`explain` calls a model provider. The model words the findings and produces none; its
answer is kept only if every number and address it states is in the report items it
cites. The report becomes a draft to approve. Exit status, the checks and the eval are on
the [analyst agent page](../../docs/features/risk-monitoring/analyst-agent.md).

### Serve the approved reports to an agent

```bash
uv run riskdesk mcp reports     # an MCP server on standard input and output
```

`mcp` is read-only: it loads the approved reports once and answers four tools from them
(`list_markets`, `get_report`, `list_findings`, `get_evidence`). With
`RISKDESK_RPC_URL_<chain id>` set, three more read that chain now (`read_market`,
`read_vault`, `assess_market`), each answer naming its block and the command that reads
it again; without one, or with `--offline`, they answer from the stored reports and say
so. It exits 0 when the
client closes the connection and 3 when the directory holds a file that is not a report.
Client configuration, tool arguments and the untrusted marking are on the
[MCP server page](../../docs/features/risk-monitoring/mcp-server.md).


`feed` exits 0 with no finding, 1 when it recorded findings, 2 with no RPC URL and 3 when
the read failed, so a scheduler can alert on it. `check-oracle` exits 0 when no finding
reaches `--fail-on` (default `medium`), 1 when one does, and 3 for an unreadable document;
`check-liveness`, `check-control`, `check-backing`, `check-supply` and `check-exit` do
the same.
`feed-history`, `token-control`, `token-backing`, `token-supply` and `market-quote` exit 0 when every item is read or cached, 2 with no RPC URL and 3 when a read failed.

| Variable | Default | Used for |
|---|---|---|
| `RISKDESK_RPC_URL` | none (required by `feed`) | JSON-RPC endpoint |
| `RISKDESK_RPC_URL_<chain id>` | `RISKDESK_RPC_URL` | Endpoint for one chain: `_1` Ethereum, `_8453` Base |
| `RISKDESK_RPC_PACE` | `0` | Seconds to wait between two requests of a reading command; set `0.4` for a metered node that answers HTTP 429 |
| `RISKDESK_ARCHIVE_RPC_URL_<chain id>` | unset | Archive endpoint, read only by the backtest recorder |
| `RISKDESK_MORPHO_API` | `https://blue-api.morpho.org/v0` | Morpho REST API used by `scan` to list candidates |
| `RISKDESK_MODEL_API_KEY` | `OPENAI_API_KEY`, else unset | Model provider key, used only by `explain` and `eval-analyst` |
| `RISKDESK_ANALYST_MODEL` | `gpt-6.1-terra` | Model that words the findings |
| `RISKDESK_GRADER_MODEL` | `gpt-6.2-sol` | Second model that grades clarity in the eval |
| `RISKDESK_AUDIT_LOG` | `.riskdesk/audit.jsonl` | One JSON line per model call |
| `RISKDESK_DB` | `.riskdesk/riskdesk.sqlite3` | Findings store |
| `RISKDESK_OUTBOX` | unset | Append each finding as a JSON line to this file |
| `RISKDESK_WEBHOOK_URL` | unset | POST each batch of findings here |

## Layout

```mermaid
flowchart LR
  CLI[app: cli, services] --> D[domain: models, health, stress, VaR, feed checks, ports]
  CLI --> A[adapters: JSON-RPC and replay, EVM reads, Morpho reader, Morpho API, Chainlink, SQLite, notifiers]
  A --> S[schema: market configuration, pydantic, exported JSON Schema]
  CLI --> C[checks: oracle source, feed liveness, collateral control, backing, supply and exit rules, pure]
  C --> S
  A -. implements ports .-> D
```

The domain imports only the standard library; `tests/unit/test_domain_is_pure.py` enforces it.
Checks import only the standard library, pydantic and the schema, so they cannot reach
the network; `tests/unit/test_oracle_check.py` enforces it. Storage is SQLite: one file, no server, and a test gets a fresh store in a temporary directory.

## Test it

```bash
uv run pytest tests/unit                   # pure and adapter tests, no chain
uv run pytest tests/integration            # needs anvil and forge on PATH (Foundry)
E2E_LIVE=1 RISKDESK_RPC_URL_1=... RISKDESK_RPC_URL_8453=... uv run pytest tests/live
```

Snapshot tests replay recorded chain state for 15 markets, 5 vaults and 2 feed histories
(`tests/snapshots/morpho/`) and compare the output byte for byte. A replay answers only
recorded requests, so a reader change that adds a read fails until you re-record. The
oracle check's reviewed answers sit beside them as `*.oracle.json`; regenerate them with
`uv run python -m tests.snapshots.goldens` and read the diff:

```bash
RISKDESK_RPC_URL_1=... RISKDESK_RPC_URL_8453=... uv run python -m tests.snapshots.record [id-prefix ...]
```

Integration tests start Anvil and deploy the test aggregator from `contracts/cross-chain`.
A missing binary fails the run instead of skipping it.
