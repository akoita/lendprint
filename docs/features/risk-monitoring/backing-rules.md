# Collateral backing rules

For an analyst reading a backing report, or a contributor changing a rule. The check
answers: what does this market's collateral token convert into, how many layers down,
and does any layer depend on a bridge or on this market itself?

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk token-backing --chain-id 1 --market market.json --out backings/
uv run riskdesk check-backing --backings backings/ market.json   # exit 1 on medium or worse
```

`token-backing` is the only step that reads the chain. It reads each token once and skips
a token already in `backings/`; pass `--refresh` to read it again. `check-backing` is
pure: it reads the market document and the cached backing document, with no network. The
code is `src/riskdesk/checks/backing.py`, and each rule's fixtures are in
`tests/unit/test_backing_check.py`.

Who controls each token is a separate check: see [control rules](control-rules.md).

## How it works

```mermaid
flowchart LR
    token[Collateral token] -->|"SY()"| sy[Standardized-yield token]
    sy -->|"yieldToken()"| share[Vault share]
    share -->|"asset()"| asset[Asset: no getter answers, the walk ends]
```

`token-backing` pins one block and walks down from the token. At each layer it asks which
token the layer converts into, with these getters in this order. The first that answers
with another address names the next layer.

| Getter | Layer kind | Rate read |
|---|---|---|
| `SY()` | `pendle_pt`: a Pendle principal token | None: it redeems one for one at `expiry()`, which is recorded |
| `yieldToken()` | `pendle_sy` when `assetInfo()` answers too, else `wrapper` | `exchangeRate()` |
| `asset()` | `vault_share`: an ERC-4626 share | `convertToAssets(one whole share)`, with `totalAssets()` |
| `stETH()`, `eETH()`, `underlying()` | `wrapper` | `stEthPerToken()`, `getRate()` or `exchangeRate()`, whichever answers first |
| none | `end` | |

The walk stops when no getter answers, when it meets a token a second time (the document
names it in `cycle`), or after 6 layers (`truncated: true`).

Each layer also records:

- **Bridges it names.** `endpoint()` is a LayerZero token, `getCCIPAdmin()` a token
  registered for Chainlink CCIP, `bridge()` with `remoteToken()` an OP Stack standard
  bridged token, and `bridge()` alone a custom bridge.
- **Morpho markets.** For a MetaMorpho vault, the market ids in its withdraw queue.

## Rule catalogue

Rule ids are stable: a published id never changes meaning.

| Rule | Severity | Fires when | Evaluated |
|---|---|---|---|
| `backing.circular` | high | The walk met a token a second time: the chain loops | Always |
| `backing.own_market` | high | A layer is a MetaMorpho vault with this market in its withdraw queue | Always; only MetaMorpho queues are read |
| `backing.deep_chain` | medium | More than 3 layers lie below the collateral token | Unevaluated when the walk was cut at 6 layers with 3 or fewer counted |
| `backing.bridge_dependency` | low | A layer names a bridge. One finding per layer | Always |
| `backing.rate_unknown` | info | A vault share, wrapper or standardized-yield layer answered none of the rate calls | Always |

Thresholds are in `Limits` in the code. Each finding names the chain or the layer, the
block the backing document was read at, and JSON Pointers into the documents. Pointers
that start with `/backing` point into the token's backing document; the others point into
the market document. Without a backing document for the market's collateral token on the
same chain, every rule is unevaluated.

The report also lists every layer: its symbol, kind, the getter that led to the next
layer, its rate and the call that gave it, and its bridges.

## Fixtures

Each rule has one true positive and one true negative. Backing documents were recorded on
2026-12-20 at Ethereum block 26,669,391 and Base block 72,764,461, with every RPC answer
(`tests/snapshots/tokens/`). Where no recorded market lends against a token, its document
is served as the collateral of a recorded market; the table says so.

| Rule | True positive | True negative |
|---|---|---|
| `backing.circular` | USPC's document with its chain closed on itself (built in the test) | USPC as recorded |
| `backing.own_market` | steakUSDC, a MetaMorpho vault share, served as the collateral of WBTC/USDC, a market in its withdraw queue | USPC |
| `backing.deep_chain` | PT-fxSAVE (served): PT, SY-fxSAVE, fxSAVE, fxSP, fxUSD, 4 layers below | PT-USD3: PT, SY-USD3, USD3, USDC, 3 layers below |
| `backing.bridge_dependency` | kBTC: a LayerZero token. cbETH on Base (served): OP Stack bridged | wstETH |
| `backing.rate_unknown` | dCOMP (served): `underlying()` with no rate call | wstETH: `stEthPerToken()` |

Cycles, the layer limit, a token that names itself and the four bridge kinds also run
against a hand-built chain in `tests/unit/test_token_backing.py`.

To re-record the documents, or rewrite them from their recordings after a schema change:

```bash
RISKDESK_RPC_URL_1=<Ethereum RPC URL> RISKDESK_RPC_URL_8453=<Base RPC URL> \
  uv run python -m tests.snapshots.record_tokens --backing-only
uv run python -m tests.snapshots.record_tokens --replay
```

## Results

On 2026-12-20 the reader and the check ran over the 175 collateral tokens of the markets
Morpho lists on Ethereum, at block 26,669,326, in 4,643 RPC requests.

| Result | Tokens |
|---|---|
| No layer below the token (`end`) | 77 of 175 |
| 1, 2 or 3 layers below | 51, 24 and 21 |
| `backing.deep_chain` (4 layers below) | 2: PT-fxSAVE (April 2027 and October 2026) |
| Top layer is a vault share, a principal token, a wrapper | 53, 38 and 7 |
| `backing.bridge_dependency` | 15 tokens: 11 CCIP and 8 LayerZero bridges named across their layers |
| `backing.rate_unknown` | 12 |
| `backing.circular`, `backing.own_market` | 0 |

No listed collateral was a MetaMorpho vault share on that day, so `backing.own_market`
had nothing to compare. More than half of the listed collateral tokens rest on at least
one other token.

## Limits

- Only what a token says about itself is read. A reserve held off chain (a custodian's
  bitcoin, a bank account, a fund) is not seen: such a token is one `end` layer.
- `end` means no known getter answered. It is not proof that nothing lies below. Rebasing
  tokens, liquid restaking tokens with a separate manager contract, Curve and Balancer
  pool tokens, and Aave tokens are not walked.
- The walk follows one underlying per layer. A vault or pool backed by several assets
  shows only the one its getter names.
- A rate is recorded as the contract states it. It is not compared with a market price,
  and nothing checks that the layer holds the assets it reports.
- `backing.own_market` reads MetaMorpho withdraw queues only. A Morpho Vault V2, or any
  other route by which the collateral's issuer lends in this market, is not seen.
- A bridge is recorded when the token names one through these getters. A bridged token
  that names none shows no bridge. Rate limits and security settings of a bridge are not
  read.
- A bridge that holds the token in escrow, without the token naming it, is not found.
  rsETH on Ethereum is the known case: its bridge is a separate contract that holds
  rsETH, and the token has no getter for it. Finding it needs the token's largest
  holders, which a node does not serve at one block. The two ways to get them were
  weighed on 2026-12-20 and not built: every `Transfer` log since deployment costs one
  request per 10,000 blocks and returns every transfer of a traded token, and an indexer
  is a new outside dependency. The [backtest scoreboard](backtest-scoreboard.md) counts
  the rsETH incident as missed for this reason.
- Recent mints and burns are a separate check: see [supply rules](supply-rules.md). The
  liquidity a liquidator can exit into is not checked.
