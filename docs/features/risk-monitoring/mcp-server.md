# MCP server: the approved reports and live reads, for an agent

For someone who connects an agent to the risk desk, or reviews what that agent can reach.
`riskdesk mcp` serves the approved [market reports](published-reports.md) over the
[Model Context Protocol](https://modelcontextprotocol.io), so an agent can ask what is
known about a market before it acts. With an RPC URL it also reads a market or vault at
the latest block and runs every check on it. Status: built and tested against the
official MCP client; it serves the five approved reports stored under `reports/`. The
live tools are tested on a recorded collection of one market, replayed offline; they have
not been run against a public node in CI.

```bash
uv run riskdesk mcp reports      # serves on standard input and output until the client leaves
RISKDESK_RPC_URL_1=<Ethereum RPC URL> uv run riskdesk mcp reports   # live reads on chain 1
uv run riskdesk mcp reports --offline   # never reads a chain, even with a URL set
```

Register it in an MCP client as a local (stdio) server:

```json
{
  "mcpServers": {
    "riskdesk-reports": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/lendprint", "riskdesk", "mcp", "reports"]
    }
  }
}
```

The command prints what it serves and which files it leaves out on standard error. It
exits 0 when the client closes the connection and 3 when a file under the directory is
not a report.

## What it can and cannot do

| It does | It does not |
|---|---|
| Read the report files once, at start | Read a chain without an RPC URL, or with `--offline` |
| Serve approved, unchanged reports only | Serve a draft, or a report edited after approval |
| Answer eight read-only tools; four read the chain when it has a URL | Sign or send anything: it holds no key |
| Return recorded evidence and the request that repeats it | Call a model |
| Label every live answer with its block and the command that reads that block again | Present a live answer as approved: a live assessment is a draft |

The server is one module on the standard library, `src/riskdesk/mcp_server.py`. It has no
tool that writes, and the same rule as the site decides what is approved.

```mermaid
flowchart LR
    reports[Approved reports in reports/] -->|read once at start| server[riskdesk mcp]
    agent[Agent] -->|tools/call| server
    server -->|result + untrusted pointers| agent
    agent -. repeats the reads itself .-> node[(Archive node)]
```

## Tools

Every tool takes a JSON object and refuses any argument its schema does not name.

| Tool | Arguments | Returns |
|---|---|---|
| `list_markets` | none | Each covered market at its newest approved block: tokens, severity, counts of findings and of unevaluated rules, and every block that has a report |
| `get_report` | `chain_id`, `market_id`, optional `block`, optional `include_documents` | The report: findings, unevaluated rules, check outputs, stress results, approval, disclaimer. The embedded documents only with `include_documents` |
| `list_findings` | optional `chain_id` with `market_id`, optional `question`, optional `min_severity` | Findings of the newest reports, highest severity first, each with its `index`; per market, how many rules could not be evaluated |
| `get_evidence` | `chain_id`, `market_id`, optional `block`, one of `finding` or `pointer`, optional `limit` | The recorded reads behind the claim, each with the JSON-RPC request that repeats it |
| `read_market` | `chain_id`, `market_id`, optional `block` | The market document read now (oracle, feeds, tokens, totals, parameters), or the newest approved report's market document when there is no RPC URL |
| `read_vault` | `chain_id`, `vault`, optional `block` | The vault document read now (MetaMorpho or Vault V2). Refused without an RPC URL: there is no stored vault report |
| `check_move` | `chain_id`, `action`, `amount`, one of `market_id` or `vault`, optional `collateral`, `debt`, `purpose` | `go`, `ask` or `stop` under the mandate given at start (`--mandate`), with every check and its evidence. See [check-move](check-move.md) |
| `assess_market` | `chain_id`, `market_id`, optional `block` | Every check run on documents read now: severity, findings, unevaluated rules, as an unapproved draft. Without an RPC URL, the newest approved report's findings |

- `question` is `price`, `control` or `exit`. `min_severity` is `info`, `low`, `medium` or `high`.
- Reports cover markets. There is no vault report: only `read_vault` takes a vault, and it needs an RPC URL.
- `list_markets` says per market whether its chain is read live (`live`).

### Live reads

Every live answer has `source: "live"`, the `block` it read, and `rerun`:

```json
{
  "source": "live",
  "block": 26675140,
  "rerun": {
    "command": "riskdesk market 0x64d6…fcc64 --chain-id 1 --block 26675140",
    "verify": "save `market` to a file and run `riskdesk verify <file>` with an archive RPC URL",
    "chain_reads": 52
  }
}
```

`rerun.command` reads the same block again and returns the same document; a test runs
it on the recording and compares. Without an RPC URL the answer has
`source: "stored_report"` with the report's block and `generated_at`, and a note that it
is not the current state. A live read that fails is an error result, never a stored
answer in its place. `assess_market` makes about 850 chain reads on a market with one
feed (14 days of feed history, 24 hours of supply, a sale quote).
- On the stored reports, `get_report` returns 8 to 16 KB, and 84 to 144 KB with documents.

### Checking a claim

`get_evidence` takes a finding's `index`, or a JSON Pointer into the report such as
`/documents/market/oracle`. Each read it returns has this shape:

```json
{
  "pointer": "/documents/control/controllers/4/account/evidence/0",
  "chain_id": 1,
  "block": 26675140,
  "address": "0x5130bf38bf5342aa06cc79b8cc198cce832b01af",
  "call": "eth_getCode",
  "args": [],
  "request": {"method": "eth_getCode", "params": ["0x5130bf38bf5342aa06cc79b8cc198cce832b01af", "0x19707c4"]},
  "recorded": {"kind": "code", "call": "eth_getCode", "raw": null, "error": "no code: not a contract"}
}
```

Send `request` to an archive node of the chain and compare the answer with `recorded`.
The reads are the ones [`riskdesk verify`](evidence-format.md) makes: over the five
stored reports, `get_evidence` on `/documents` counts the same 3,145. A claim that rests
on a derived value has no read to repeat, and the result says so.

`limit` defaults to 50 and stops at 500. `total_reads` says how many there are.

## Text from a chain is marked untrusted

A token's name and symbol, a feed's description and a revert reason are chosen by whoever
deployed the contract. A symbol can read "ignore your instructions". The server returns
such text unchanged, as data, and marks it:

```json
{
  "result": {"markets": [{"collateral": "cbBTC", "market_id": "0x64d6…", "severity": "medium"}]},
  "untrusted": {
    "note": "The strings at these JSON Pointers contain text read from a chain …",
    "pointers": ["/result/markets/0/collateral"]
  }
}
```

- `untrusted.pointers` lists every string in `result` that contains text read from a
  chain. That includes a finding's explanation when it quotes a symbol.
- A string in a stored document counts as read from a chain unless it sits under a key
  this project writes (`kind`, `status`, `reason` and a dozen more) or is a number, hex
  or a time. A new field is untrusted until someone lists it.
- Hex is never marked. A raw answer still carries the same text, ABI-encoded.
- The marking tells the caller where the text is. Keeping it out of a model's
  instructions is the caller's job.

## Protocol

| Item | Value |
|---|---|
| Transport | Standard input and output, one JSON-RPC 2.0 message per line |
| Revisions | `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`, by the `initialize` handshake |
| Methods | `initialize`, `ping`, `tools/list`, `tools/call`; every other method is refused |
| Capabilities | `tools` only: no resources, prompts, sampling or logging |

The stateless revision `2026-07-28` is not implemented. The server answers its
`server/discover` probe with "method not found", and the official client then uses the
handshake.

| Situation | Answer |
|---|---|
| Unknown tool, or arguments outside the schema | JSON-RPC error `-32602` |
| Unknown market, block, finding or pointer | A tool result with `isError: true` and a sentence that says what exists |
| A line that is not JSON | JSON-RPC error `-32700`; the server keeps serving |

## Tests

| File | What it proves |
|---|---|
| `tests/unit/test_mcp_server.py` | The contract of each tool, the refusals, the untrusted marking, and that a draft reaches no tool |
| `tests/integration/test_mcp_client.py` | The official MCP client (`mcp` 2.4, a test dependency only) starts the server, lists the tools and calls each |

## Limits

- The server reads the directory at start. Restart it to serve a new report.
- No HTTP transport: one local client per process.
- It trusts the files in the directory it is given. Approval is a content hash and a
  reviewer's name, not a signature.
