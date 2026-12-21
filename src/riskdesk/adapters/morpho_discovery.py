"""Rank discovery candidates by size, read on chain at the reader's block.

The Morpho API lists candidates without sizes. Sizes are read from the chain
(``market()`` for a market, ``totalAssets()`` for a vault) and converted to USD with a
Chainlink feed for the loan token, so markets in different tokens can be compared.

The USD value only *chooses what to read*. It never appears in a market document. That is
why four tokens are priced through a feed for the asset they track (WETH, WBTC, EURC and
EURCV on Ethereum) and why feed staleness is not checked here. A token with no feed in ``USD_FEEDS``
is not ranked, and the ranking says so: nothing is dropped silently.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.morpho_api import MarketCandidate, VaultCandidate

# token -> Chainlink USD aggregator, lowercase. Each feed's description() was read on chain
# on 2026-12-20.
USD_FEEDS: dict[int, dict[str, str]] = {
    1: {
        # USDC, USDT, DAI, PYUSD, cbBTC, RLUSD, USDS: the token's own USD feed.
        "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "0x8fffffd4afb6115b954bd326cbe7b4ba576818f6",
        "0xdac17f958d2ee523a2206206994597c13d831ec7": "0x3e7d1eab13ad0104d2750b8863b489d65364e32d",
        "0x6b175474e89094c44da98b954eedeac495271d0f": "0xaed0c38402a5d19df6e4c03f4e2dced6e29c1ee9",
        "0x6c3ea9036406852006290770bedfcaba0e23a0e8": "0x8f1df6d7f2db73eece86a18b4381f4707b918fb1",
        "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": "0x2665701293fcbeb223d11a08d826563edcce423a",
        "0x8292bb45bf1ee4d140127049757c2e0ff06317ed": "0x26c46b7ad0012ca71f2298ada567dc9af14e7f2a",
        "0xdc035d45d973e3ec169d2276ddab16f1e407384f": "0xff30586cd0f29ed462364c7e81375fc0c71219b1",
        # WETH through ETH/USD, WBTC through BTC/USD, EURC and EURCV through EUR/USD:
        # ranking only.
        "0x5f7827fdeb7c20b443265fc2f40845b715385ff2": "0xb49f677943bc038e9857d61e7d053caa2c1734c1",
        "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "0x5f4ec3df9cbd43714fe2740f5e3616155c5b8419",
        "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": "0xf4030086522a5beea4988f8ca5b36dbc97bee88c",
        "0x1abaea1f7c830bd89acc67ec4af516284b1bc33c": "0xb49f677943bc038e9857d61e7d053caa2c1734c1",
    },
    8453: {
        # USDC, cbBTC, EURC: the token's own USD feed. WETH through ETH/USD.
        "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": "0x7e860098f58bbfc8648a4311b374b1d669a2bc6b",
        "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": "0x07da0e54543a844a80abe69c8a12f22b3aa59f9d",
        "0x60a3e35cc302bfa44cb288bc5a4f316fdb1adb42": "0xdae398520e2b67cd3f27aef9cf14d93d927f8250",
        "0x4200000000000000000000000000000000000006": "0x71041dddad3595f9ced3dccfbe3d1f4b0a16bb70",
    },
}


@dataclass
class Ranking:
    """The largest candidates first, and an account of every candidate that was not ranked."""

    top: list[str]
    candidates: int
    ranked: int = 0
    #: token address -> number of candidates left out because the token has no usable price
    unpriced: dict[str, int] = field(default_factory=dict)
    #: candidates whose size read failed
    unread: int = 0

    def summary(self) -> dict[str, object]:
        return {
            "candidates": self.candidates,
            "ranked": self.ranked,
            "unpriced_tokens": dict(sorted(self.unpriced.items())),
            "unread": self.unread,
        }


class _Prices:
    """USD value of a token amount, in units of 1e-18 USD. Reads each token once."""

    def __init__(self, evm: EvmReader):
        self._evm = evm
        self._feeds = USD_FEEDS.get(evm.chain_id, {})
        self._rates: dict[str, tuple[int, int] | None] = {}

    def _rate(self, token: str) -> tuple[int, int] | None:
        """``(answer, decimals of feed + decimals of token)``, or None if any read fails."""
        feed = self._feeds.get(token)
        if feed is None:
            return None
        answer = self._evm.call(
            feed, "latestRoundData()", ["uint80", "int256", "uint256", "uint256", "uint80"]
        )
        feed_decimals = self._evm.call(feed, "decimals()", ["uint8"])
        token_decimals = self._evm.call(token, "decimals()", ["uint8"])
        if not (answer.values and feed_decimals.values and token_decimals.values):
            return None
        price = int(str(answer.values[1]))
        if price <= 0:
            return None
        return price, int(str(feed_decimals.values[0])) + int(str(token_decimals.values[0]))

    def usd_e18(self, token: str, amount: int) -> int | None:
        if token not in self._rates:
            self._rates[token] = self._rate(token)
        rate = self._rates[token]
        if rate is None:
            return None
        price, decimals = rate
        usd: int = amount * price * 10**18 // 10**decimals
        return usd


def _rank(prices: _Prices, sized: Sequence[tuple[str, str, int | None]], first: int) -> Ranking:
    """``sized`` is ``(identifier, token, amount or None if the read failed)``."""
    ranking = Ranking(top=[], candidates=len(sized))
    valued: list[tuple[int, str]] = []
    for identifier, token, amount in sized:
        if amount is None:
            ranking.unread += 1
            continue
        usd = prices.usd_e18(token, amount)
        if usd is None:
            ranking.unpriced[token] = ranking.unpriced.get(token, 0) + 1
            continue
        valued.append((usd, identifier))
    ranking.ranked = len(valued)
    # Largest first; the identifier breaks ties so the order is reproducible.
    valued.sort(key=lambda item: (-item[0], item[1]))
    ranking.top = [identifier for _, identifier in valued[:first]]
    return ranking


def rank_markets(
    evm: EvmReader, morpho: str, candidates: Sequence[MarketCandidate], first: int
) -> Ranking:
    """The ``first`` largest markets by supplied assets, valued in USD."""
    prices = _Prices(evm)
    feeds = USD_FEEDS.get(evm.chain_id, {})
    sized: list[tuple[str, str, int | None]] = []
    for candidate in candidates:
        if candidate.loan_token not in feeds:
            # No price, so no rank: skip the size read.
            sized.append((candidate.market_id, candidate.loan_token, 0))
            continue
        read = evm.call(
            morpho,
            "market(bytes32)",
            ["uint128", "uint128", "uint128", "uint128", "uint128", "uint128"],
            [candidate.market_id],
        )
        supply = int(str(read.values[0])) if read.values else None
        sized.append((candidate.market_id, candidate.loan_token, supply))
    return _rank(prices, sized, first)


def rank_vaults(evm: EvmReader, candidates: Sequence[VaultCandidate], first: int) -> Ranking:
    """The ``first`` largest vaults by ``totalAssets()``, valued in USD."""
    prices = _Prices(evm)
    feeds = USD_FEEDS.get(evm.chain_id, {})
    sized: list[tuple[str, str, int | None]] = []
    for candidate in candidates:
        if candidate.asset not in feeds:
            sized.append((candidate.address, candidate.asset, 0))
            continue
        read = evm.call(candidate.address, "totalAssets()", ["uint256"])
        assets = int(str(read.values[0])) if read.values else None
        sized.append((candidate.address, candidate.asset, assets))
    return _rank(prices, sized, first)
