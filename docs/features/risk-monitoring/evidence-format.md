# Evidence format and `verify`

For anyone who wants to check a risk desk document without trusting who wrote it: an
analyst, another program, or an agent. Every value in a document cites the chain reads it
came from, and `riskdesk verify` makes those reads again.

```bash
export RISKDESK_RPC_URL_1=<Ethereum archive RPC URL>
uv run riskdesk verify market.json controls/1/token-0x….json   # any documents, any chains
uv run riskdesk verify market.json --calls                     # list the reads, make none
```

| Exit status | Meaning |
|---|---|
| 0 | Every read matches, and every checked value is in the answer it cites |
| 1 | A read answers differently, or a value is not in its answer. Each is listed |
| 2 | A file is not JSON |
| 3 | A read could not be made: no endpoint for the chain, the wrong chain, or a node error |

A difference outranks a failure: a run with both exits 1. The summary is JSON on standard
output; each difference is also one line on standard error. The node must serve state at
the document's block, so an old document needs an archive node.

## How it works

```mermaid
flowchart LR
    doc[Document: chain, block,<br/>values with evidence] --> plan[Collect every evidence record]
    plan -->|offline| values[Is each observed value<br/>in the raw answer it cites?]
    plan -->|one request per distinct read| node[Node at the document's block]
    node --> compare[Compare with the recorded answer]
    values --> result[Summary and exit status]
    compare --> result
```

`verify` does not use the reader's code paths for a market or a token. It reads only the
evidence records, so it works on any document that carries them: market, vault, feed
history, token control, backing, supply and sale quote.

## The evidence record

A document states its `chain_id` and `block` once. Every value is an object with a
`status`, a `value` and a list of `evidence`:

```json
{
  "status": "ok",
  "value": 18,
  "evidence": [
    {
      "kind": "eth_call",
      "address": "0x3474e45c347607dec035d90742619d09daa9596a",
      "call": "decimals()",
      "args": [],
      "raw": "0x0000000000000000000000000000000000000000000000000000000000000012",
      "error": null
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `kind` | How the read was made: see the table below |
| `address` | The contract read, lowercase |
| `call` | The function signature, `name(type,...)`, or `storage[<slot>]`, or `eth_getCode` |
| `args` | The arguments as strings, in order: addresses and `bytes32` as hex, integers in decimal |
| `raw` | The node's answer as hex, unchanged; `null` when the call reverted |
| `error` | Why there is no decoded value: `reverted: …`, `empty result: …`, `no code: …` |

The calldata of an `eth_call` is the first four bytes of `keccak256(call)` followed by
each argument as one 32-byte word. `verify --calls` prints it for every record, with the
chain, block and target, so any client can make the same request:

```bash
cast call <address> <calldata> --block <block> --rpc-url <url>
```

## What each kind of record is checked against

| Record | Request made again | It matches when |
|---|---|---|
| `eth_call` with `raw` | `eth_call` at the block | The answer is the same bytes |
| `eth_call` with `error: reverted` | `eth_call` at the block | The call still reverts |
| `eth_call` whose first argument is `from <address>` | `eth_call` with that sender | Same bytes, or still a revert. The readers use it to ask whether an address may mint |
| `storage` | `eth_getStorageAt` at the block | The word is the same |
| `code` | `eth_getCode` at the block | Code is present or absent as recorded, and its hash equals the value when the value is the hash |
| `getRoundData(uint80)` with a range and no `raw` | One `eth_call` per round in the value | Round id, answer and update time are the same |
| `derived` with an event signature and a transaction hash in `raw` | `eth_getTransactionReceipt` | The transaction logged that event on that contract with those topics, in the stated block |
| `derived` or `constant` with no address | None | Not re-executed: it is a rule the reader applied, not a read |

The same read cited from several values is made once. Before any read, `verify` asks the
endpoint for its chain id and refuses an endpoint that serves another chain.

## The value check

A changed `raw` is caught by the node. A changed `value` beside an untouched `raw` is
caught offline: for a value that cites exactly one call or storage read, every number,
address and string in it must appear in the raw answer.

Not judged, and counted as `not_checked` in the summary:

- A boolean. It is the reader's interpretation (`has a blacklist`), not a word of the answer.
- A value that cites several reads or none. It is computed from them.

## What this does not show

- **That a derived value is computed correctly.** `verify` proves the reads are real. To
  check the arithmetic on top of them, run the reader again at the same block and compare
  the documents.
- **That the document is complete.** A read the writer left out is not noticed.
- **That findings follow from the document.** Run the offline `check-*` command on the
  verified document; the checks are deterministic.
- **Anything about a node that lies consistently.** Use an endpoint you trust, or two.

## Measured

On 2026-12-21, six stored documents of one market at Ethereum block 24,659,163 (market,
feed history, token control, backing, supply, sale quote) against an archive node:
228 reads matched, 0 differed, 0 failed; 35 values consistent, 10 not checked; 3 derived
records not re-executed. Offline, the 20 recorded market and vault documents in
`tests/snapshots/morpho/` verify against their recordings: 1,509 reads, all matching.

The code is `src/riskdesk/verify.py`. Tests: `tests/unit/test_verify.py`, and
`tests/integration/test_verify.py` on Anvil, which tampers with a raw answer and with a
value and expects exit 1.
