"""Who has borrowed in a market, from Morpho's ``Borrow`` events."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from riskdesk.adapters.evm import EvmReader, keccak256
from riskdesk.adapters.jsonrpc import RpcError

#: ``Borrow(bytes32 id, address caller, address onBehalf, address receiver, uint256, uint256)``
BORROW = "0x" + keccak256(b"Borrow(bytes32,address,address,address,uint256,uint256)").hex()
MARKET = ["uint128", "uint128", "uint128", "uint128", "uint128", "uint128"]


class Borrowers(BaseModel):
    """The addresses with a debt in a market at a block, found from its ``Borrow`` events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chain_id: int
    market_id: str
    from_block: int
    to_block: int
    #: How many addresses ever borrowed. ``borrowers`` holds those that still owe.
    ever: int
    borrowers: list[str]


def creation_block(evm: EvmReader, morpho: str, market_id: str) -> int:
    """The first block where the market exists, by bisection on its ``lastUpdate``."""

    def exists(block: int) -> bool:
        reader = evm.at(block)
        read = reader.call(morpho, "market(bytes32)", MARKET, [market_id])
        evm.requests += reader.requests
        return read.values is not None and int(str(read.values[4])) > 0

    if not exists(evm.block):
        raise LookupError(f"market {market_id} does not exist at block {evm.block}")
    low, high = 0, evm.block  # the market does not exist at low, exists at high
    while high - low > 1:
        middle = (low + high) // 2
        if exists(middle):
            high = middle
        else:
            low = middle
    return high


def read_borrowers(evm: EvmReader, morpho: str, market_id: str, step: int = 10_000) -> Borrowers:
    """Scan ``Borrow`` events from the market's creation to the reader's block, then keep
    the addresses that still owe at that block.

    ``step`` is the block range per request: archive plans cap it.
    """
    market_id = market_id.lower()
    first = creation_block(evm, morpho, market_id)
    found: set[str] = set()
    for start in range(first, evm.block + 1, step):
        end = min(start + step - 1, evm.block)
        for log in evm.logs(morpho, [BORROW, market_id], start, end):
            topics = log.get("topics")
            if not isinstance(topics, list) or len(topics) < 3:
                raise RpcError(f"a Borrow log of market {market_id} has no borrower topic")
            found.add("0x" + str(topics[2])[-40:].lower())
    everyone = sorted(found)
    positions = evm.calls(
        morpho,
        "position(bytes32,address)",
        ["uint256", "uint128", "uint128"],
        [[market_id, account] for account in everyone],
    )
    owing = []
    for account, read in zip(everyone, positions, strict=True):
        if read.values is None:
            raise RpcError(f"cannot read the position of {account} in market {market_id}")
        if int(str(read.values[1])):
            owing.append(account)
    return Borrowers(
        chain_id=evm.chain_id,
        market_id=market_id,
        from_block=first,
        to_block=evm.block,
        ever=len(everyone),
        borrowers=owing,
    )
