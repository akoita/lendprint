# Collateral supply rules

For an analyst reading a supply report, or a contributor changing a rule. The check
answers: did the supply of this market's collateral token just move a lot, and can a
mint role create supply that nothing on chain bounds?

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk token-supply  --chain-id 1 --market market.json --out supplies/
uv run riskdesk token-control --chain-id 1 --market market.json --out controls/
uv run riskdesk token-backing --chain-id 1 --market market.json --out backings/
uv run riskdesk check-supply --supplies supplies/ --controls controls/ --backings backings/ market.json
```

The three `token-*` commands read the chain, once per token; a token already in its
cache directory is skipped unless you pass `--refresh`. `check-supply` is pure: it reads
the market document and the cached documents, with no network. It exits 1 on a finding
of medium severity or worse. `--controls` and `--backings` are optional; the rules that
need them are then unevaluated. The code is `src/riskdesk/checks/supply.py`, and each rule's
fixtures are in `tests/unit/test_supply_check.py`.

The control and backing documents have their own checks: see
[control rules](control-rules.md) and [backing rules](backing-rules.md).

## How it works

```mermaid
flowchart LR
    logs[Transfer logs of the token] -->|token-supply, once| supply[Supply document]
    supply --> check[check-supply, offline]
    control[Control document] -.optional.-> check
    backing[Backing document] -.optional.-> check
    market[Market document] --> check
    check --> M[what was measured]
    check --> F[findings]
    check --> U[unevaluated]
```

A mint is a `Transfer` from the zero address; a burn is a `Transfer` to it.
`token-supply` pins one block, measures the chain's block time over the last 1,000
blocks, and turns the window (`--hours`, default 24) into a block range. It reads both
kinds of log over that range, 9,000 blocks per request. A range the node refuses is
halved and tried again; if a 500-block range is still refused, the read fails. It never
returns a window with a hole.

A supply document holds:

| Field | Meaning |
|---|---|
| `block`, `block_timestamp` | The block the window ends at, and its time |
| `from_block`, `from_timestamp` | Where the window starts |
| `total_supply` | `totalSupply()` at the block |
| `mints`, `burns` | For each: `count`, `total`, and the 5 `largest` events with block, transaction, account and amount |

## Rule catalogue

Rule ids are stable: a published id never changes meaning.

| Rule | Severity | Fires when | Evaluated |
|---|---|---|---|
| `supply.large_mint` | medium | One mint in the window is 5% or more of the total supply, and the backing document shows nothing below the token | Needs the supply document, and the backing document when a mint reaches the limit |
| `supply.large_deposit` | info | The same, for a token that converts into another: the mint is a deposit | As above |
| `supply.fast_growth` | low | Mints less burns in the window are 10% or more of the total supply | Needs the supply document and a total supply |
| `supply.fast_shrink` | low | Burns less mints in the window are 10% or more of the total supply | As above |
| `supply.unbounded_mint_authority` | low | The control document shows a mint role held by a non-zero account, and the backing document shows nothing below the token | Needs both documents |

Thresholds are in `Limits` in the code. Shares are measured against the total supply at
the end of the window. Each finding states the amounts, the transaction or the counts,
the window and the block. Pointers that start with `/supply`, `/control` or `/backing`
point into that document; the others point into the market document.

The report also states what was measured: the window in seconds, mints and burns (count
and total), the net change and the largest mint in basis points of supply.

## Fixtures

Each rule has one true positive and one true negative. Supply documents were recorded on
2026-12-20 at Ethereum block 26,669,393 over 24 hours, with every RPC answer
(`tests/snapshots/tokens/`).

| Rule | True positive | True negative |
|---|---|---|
| `supply.large_mint` | cbBTC: its one recorded mint is 0.19% of supply, checked at a limit of 0.19% | cbBTC at the stated 5% |
| `supply.large_deposit` | armUSDTp (served as the collateral of the recorded wstETH market): one deposit of 5.78% | PT-USD3: largest mint 3.53% |
| `supply.fast_growth` | PT-USD3 with mints and burns swapped in the test: +11.18% | kBTC: -0.11% |
| `supply.fast_shrink` | PT-USD3 (July 2027) as recorded: -11.18% in 24 hours | kBTC |
| `supply.unbounded_mint_authority` | cbBTC: `masterMinter()` is held, and nothing lies below the token | kBTC: no mint role found |

No listed token minted 5% of an unbacked supply in one transaction on the recorded day,
and none grew 10%. Those two true positives therefore lower a limit or mirror a recorded
flow, as the table says. The reader's chunking, its refusal handling and the log filters
run against a hand-built node in `tests/unit/test_token_supply.py`.

To re-record the documents, or rewrite them from their recordings after a schema change:

```bash
RISKDESK_RPC_URL_1=<Ethereum RPC URL> uv run python -m tests.snapshots.record_tokens --supply-only
uv run python -m tests.snapshots.record_tokens --replay
```

## Results

On 2026-12-20 the reader ran over the 175 collateral tokens of the markets Morpho lists
on Ethereum, for the 24 hours before block 26,669,377, in 1,403 RPC requests.

| Result | Tokens |
|---|---|
| No mint and no burn in 24 hours | 93 of 175 |
| One mint of 5% of supply or more | 1: armUSDTp, a vault share (a deposit) |
| Supply shrank 10% or more | 2: PT-reUSD (December 2026, matured) and PT-USD3 (July 2027) |
| Supply grew 10% or more | 0 |
| A mint role with nothing below the token | 7: cbBTC, USDC, UNI, AA_FalconXUSDC, ftUSD, USDe, trUSD |

The last row combines the control and backing runs of the same day.

## Limits

- Only `Transfer` logs to and from the zero address count. A rebasing token, or a token
  that issues with its own event (USDT), shows no mint while its total supply moves.
- The window is short. The public Ethereum endpoint used here serves logs for about the
  last 10,000 blocks (33 hours); a longer `--hours` needs an archive endpoint. On Base,
  24 hours is about 430,000 blocks, read in about 100 requests.
- A deposit is told from a bare mint by the backing document only. A token whose backing
  the reader cannot walk is treated as having nothing below it.
- `supply.unbounded_mint_authority` sees only the mint roles the control reader knows
  (`masterMinter()`, `minter()`, `supplyController()`). An owner who can mint through
  another function is not seen. A mint cap enforced in the token's code is not read.
- Bridge mints look like any other mint. See the bridges a token names in its backing
  report.
- The check does not compare supply with a reserve. Proof-of-reserve feeds are not read.
