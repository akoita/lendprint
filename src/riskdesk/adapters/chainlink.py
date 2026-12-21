"""Read Chainlink-style AggregatorV3 feeds over JSON-RPC ``eth_call``."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from riskdesk.adapters.jsonrpc import JsonRpc, RpcError
from riskdesk.domain.models import PriceReading

__all__ = ["ChainlinkFeed", "JsonRpc", "RpcError"]

# keccak256 selectors
DECIMALS = "0x313ce567"  # decimals()
LATEST_ROUND_DATA = "0xfeaf968c"  # latestRoundData()


def _words(raw: bytes, n: int) -> list[bytes]:
    if len(raw) < 32 * n:
        raise RpcError(f"expected {n} ABI words, got {len(raw)} bytes")
    return [raw[32 * i : 32 * (i + 1)] for i in range(n)]


def _uint(word: bytes) -> int:
    return int.from_bytes(word, "big")


def _int(word: bytes) -> int:
    return int.from_bytes(word, "big", signed=True)


class ChainlinkFeed:
    """``PriceFeed`` port over an AggregatorV3Interface contract."""

    def __init__(self, rpc: JsonRpc):
        self._rpc = rpc
        self._decimals: dict[str, int] = {}

    def decimals(self, feed: str) -> int:
        if feed not in self._decimals:
            (word,) = _words(self._rpc.eth_call(feed, DECIMALS), 1)
            self._decimals[feed] = _uint(word)
        return self._decimals[feed]

    def latest(self, feed: str) -> PriceReading:
        round_id, answer, _started, updated_at, _answered = _words(
            self._rpc.eth_call(feed, LATEST_ROUND_DATA), 5
        )
        scale = Decimal(10) ** self.decimals(feed)
        return PriceReading(
            source=feed.lower(),
            answer=Decimal(_int(answer)) / scale,
            updated_at=datetime.fromtimestamp(_uint(updated_at), UTC),
            round_id=_uint(round_id),
        )
