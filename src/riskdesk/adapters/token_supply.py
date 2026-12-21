"""Read a token's recent mints and burns into a ``TokenSupply`` document.

A mint is a ``Transfer`` from the zero address and a burn is a ``Transfer`` to it. The
reader measures the chain's block time, turns the window into a block range that ends at
the pinned block, and reads both kinds of log over it in chunks.

Public nodes cap how far back logs go and how many they return. A chunk the node refuses
is halved and tried again; when a small chunk is still refused the read fails and says
so, instead of returning a window with a hole in it.
"""

from __future__ import annotations

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.jsonrpc import RpcError
from riskdesk.adapters.morpho import MorphoReader, observed
from riskdesk.schema.market_config import SupplyEvent, SupplyFlow, TokenSupply

DAY = 86_400
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO_TOPIC = "0x" + "00" * 32
#: Blocks per ``eth_getLogs`` request, halved on a refusal down to ``MIN_CHUNK``.
CHUNK = 9_000
MIN_CHUNK = 500
#: Blocks used to measure the chain's block time.
PROBE = 1_000
#: The largest mints and burns kept in the document.
TOP = 5


def _events(logs: list[dict[str, object]], account_topic: int) -> list[SupplyEvent]:
    events = []
    for log in logs:
        topics, data = log.get("topics"), log.get("data")
        # An ERC-721 Transfer has a fourth topic and no amount: not a supply change here.
        if not isinstance(topics, list) or len(topics) != 3 or not isinstance(data, str):
            continue
        if len(data) != 66:
            continue
        events.append(
            SupplyEvent(
                block=int(str(log["blockNumber"]), 16),
                transaction=str(log["transactionHash"]),
                account="0x" + str(topics[account_topic])[-40:],
                amount=str(int(data, 16)),
            )
        )
    return events


def _flow(events: list[SupplyEvent]) -> SupplyFlow:
    ranked = sorted(events, key=lambda e: (-int(e.amount), e.block, e.transaction))
    return SupplyFlow(
        count=len(events), total=str(sum(int(e.amount) for e in events)), largest=ranked[:TOP]
    )


def _logs(
    evm: EvmReader, token: str, topics: list[str | None], first: int, last: int
) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    start, chunk = first, CHUNK
    while start <= last:
        end = min(start + chunk - 1, last)
        try:
            found += evm.logs(token, topics, start, end)
        except RpcError as exc:
            if chunk // 2 < MIN_CHUNK:
                raise RpcError(
                    f"the node refused Transfer logs of {token} for blocks {start} to {end}: {exc}"
                ) from exc
            chunk //= 2
            continue
        start = end + 1
    return found


def read_token_supply(evm: EvmReader, token: str, seconds: int = DAY) -> TokenSupply:
    token = token.lower()
    morpho = MorphoReader(evm)
    now = evm.block_timestamp()
    probe = max(evm.block - PROBE, 0)
    elapsed = now - evm.timestamp_of(probe)
    if evm.block == probe or elapsed <= 0:
        raise RpcError(f"cannot measure the block time of chain {evm.chain_id}")
    span = seconds * (evm.block - probe) // elapsed
    first = max(evm.block - span, 0)
    mints = _logs(evm, token, [TRANSFER, ZERO_TOPIC], first, evm.block)
    burns = _logs(evm, token, [TRANSFER, None, ZERO_TOPIC], first, evm.block)
    return TokenSupply(
        chain_id=evm.chain_id,
        block=evm.block,
        block_timestamp=now,
        token=token,
        symbol=morpho._text(token, "symbol()"),
        decimals=observed(evm.call(token, "decimals()", ["uint8"]), lambda v: int(str(v[0]))),
        total_supply=observed(evm.call(token, "totalSupply()", ["uint256"]), lambda v: str(v[0])),
        from_block=first,
        from_timestamp=evm.timestamp_of(first),
        mints=_flow(_events(mints, 2)),
        burns=_flow(_events(burns, 1)),
    )
