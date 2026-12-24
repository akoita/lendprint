"""Discovery: candidates from a local HTTP server, sizes and prices from a stub chain."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import pytest

from riskdesk.adapters.evm import EvmReader, encode_args, selector
from riskdesk.adapters.jsonrpc import CallReverted, RpcError
from riskdesk.adapters.morpho_api import MarketCandidate, MorphoApi, VaultCandidate
from riskdesk.adapters.morpho_discovery import USD_FEEDS, rank_markets, rank_vaults

pytestmark = pytest.mark.unit

MORPHO = "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb"
USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
NO_FEED = "0x" + "99" * 20


def mid(n: int) -> str:
    return "0x" + n.to_bytes(32, "big").hex()


# ------------------------------------------------------------------ the API client


class _Api(BaseHTTPRequestHandler):
    """Serves ``pages[path]`` one page per request, following the cursor it handed out."""

    pages: ClassVar[dict[str, list]] = {}
    queries: ClassVar[list[tuple[str, dict]]] = []
    status = 200

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        type(self).queries.append((url.path, query))
        pages = type(self).pages.get(url.path)
        if type(self).status != 200 or pages is None:
            self.send_response(type(self).status if pages is not None else 404)
            self.end_headers()
            return
        index = int(query.get("cursor", "0"))
        body = pages[index] if isinstance(pages[index], dict) else {"data": pages[index]}
        if isinstance(pages[index], list) and index + 1 < len(pages):
            body["cursor"] = str(index + 1)
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture
def api():
    _Api.pages, _Api.queries, _Api.status = {}, [], 200
    server = HTTPServer(("127.0.0.1", 0), _Api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield MorphoApi(f"http://127.0.0.1:{server.server_port}/v0")
    server.shutdown()
    thread.join()
    server.server_close()


def market_row(n: int, chain_id: int = 1, loan: str = USDC) -> dict:
    return {
        "chain_id": chain_id,
        "market_id": mid(n).upper().replace("0X", "0x"),
        "loan_token": loan,
    }


def test_listed_markets_follows_the_cursor_and_asks_for_listed_only(api):
    _Api.pages["/v0/blue/markets"] = [[market_row(1), market_row(2)], [market_row(3)]]
    markets = api.listed_markets(1)
    assert markets == [MarketCandidate(mid(n), USDC) for n in (1, 2, 3)]
    assert [q for _, q in _Api.queries] == [
        {"chain_id": "1", "listed": "true", "limit": "1000"},
        {"chain_id": "1", "listed": "true", "limit": "1000", "cursor": "1"},
    ]


def test_rows_of_another_chain_are_dropped(api):
    # The API ignores filters it does not know; the client must not trust it to filter.
    _Api.pages["/v0/blue/markets"] = [[market_row(1), market_row(2, chain_id=8453)]]
    assert api.listed_markets(1) == [MarketCandidate(mid(1), USDC)]


def test_vaults_are_filtered_by_chain(api):
    _Api.pages["/v0/vaults-v1"] = [
        [
            {"chain_id": 1, "vault_address": "0x" + "AA" * 20, "asset_address": USDC},
            {"chain_id": 8453, "vault_address": "0x" + "bb" * 20, "asset_address": USDC},
        ]
    ]
    _Api.pages["/v0/vaults-v2"] = [
        [
            {"chain_id": 1, "vault_address": "0x" + "CC" * 20, "asset_address": USDC},
            {"chain_id": 8453, "vault_address": "0x" + "dd" * 20, "asset_address": USDC},
        ]
    ]
    assert api.vaults(1) == [
        VaultCandidate("0x" + "aa" * 20, USDC),
        VaultCandidate("0x" + "cc" * 20, USDC),
    ]
    assert [path for path, _ in _Api.queries] == ["/v0/vaults-v1", "/v0/vaults-v2"]
    assert _Api.queries[0][1] == {"chain_ids": "1", "limit": "1000"}


@pytest.mark.parametrize(
    "page",
    [{"errors": ["gone"]}, {"data": "not a list"}, [{"chain_id": 1, "market_id": mid(1)}]],
    ids=["no data", "data is not a list", "row without a loan token"],
)
def test_a_malformed_answer_is_an_error_not_an_empty_list(api, page):
    _Api.pages["/v0/blue/markets"] = [page]
    with pytest.raises(RpcError, match="Morpho API"):
        api.listed_markets(1)


def test_an_http_error_is_an_error(api):
    _Api.pages["/v0/blue/markets"] = [[market_row(1)]]
    _Api.status = 410
    with pytest.raises(RpcError, match="410"):
        api.listed_markets(1)


def test_a_missing_route_is_an_error(api):
    with pytest.raises(RpcError, match="404"):
        api.vaults(1)


# ------------------------------------------------------------------ ranking on chain


def words(*values: int) -> str:
    return "0x" + b"".join(v.to_bytes(32, "big", signed=v < 0) for v in values).hex()


class StubChain:
    """Answers ``eth_call`` from a table keyed by (address, call data); anything else reverts."""

    def __init__(self):
        self.answers: dict[tuple[str, str], str] = {}

    def set(self, address: str, signature: str, result: str, types=(), args=()):
        data = "0x" + (selector(signature) + encode_args(types, args)).hex()
        self.answers[(address, data)] = result

    def feed(self, token: str, price: int, feed_decimals: int, token_decimals: int):
        feed = USD_FEEDS[1][token]
        self.set(feed, "latestRoundData()", words(1, price, 0, 0, 1))
        self.set(feed, "decimals()", words(feed_decimals))
        self.set(token, "decimals()", words(token_decimals))

    def supply(self, market_id: str, assets: int):
        result = words(assets, 0, 0, 0, 0, 0)
        self.set(MORPHO, "market(bytes32)", result, ["bytes32"], [market_id])

    def call(self, method: str, params: list) -> object:
        assert method == "eth_call"
        try:
            return self.answers[(params[0]["to"], params[0]["data"])]
        except KeyError:
            raise CallReverted("execution reverted") from None


@pytest.fixture
def chain():
    stub = StubChain()
    stub.feed(USDC, 1_0000_0000, 8, 6)  # $1.00
    stub.feed(WETH, 2000_0000_0000, 8, 18)  # $2,000
    return stub


def test_markets_in_different_tokens_are_ranked_by_usd(chain):
    chain.supply(mid(1), 3_000_000 * 10**6)  # 3.0M USDC
    chain.supply(mid(2), 2_000 * 10**18)  # 2,000 WETH = $4.0M
    chain.supply(mid(3), 5_000_000 * 10**6)  # 5.0M USDC
    candidates = [
        MarketCandidate(mid(1), USDC),
        MarketCandidate(mid(2), WETH),
        MarketCandidate(mid(3), USDC),
    ]
    ranking = rank_markets(EvmReader(chain, 1, 100), MORPHO, candidates, first=2)
    assert ranking.top == [mid(3), mid(2)]
    assert ranking.summary() == {"candidates": 3, "ranked": 3, "unpriced_tokens": {}, "unread": 0}


def test_a_token_without_a_feed_is_reported_not_ranked(chain):
    chain.supply(mid(1), 10**6)
    candidates = [MarketCandidate(mid(1), USDC), MarketCandidate(mid(2), NO_FEED)]
    evm = EvmReader(chain, 1, 100)
    ranking = rank_markets(evm, MORPHO, candidates, first=10)
    assert ranking.top == [mid(1)]
    assert ranking.summary() == {
        "candidates": 2,
        "ranked": 1,
        "unpriced_tokens": {NO_FEED: 1},
        "unread": 0,
    }
    # One market() read and three price reads: the unpriced market costs no request.
    assert evm.requests == 4


def test_a_feed_that_answers_zero_leaves_its_token_unpriced(chain):
    chain.feed(WETH, 0, 8, 18)
    chain.supply(mid(1), 10**18)
    ranking = rank_markets(EvmReader(chain, 1, 100), MORPHO, [MarketCandidate(mid(1), WETH)], 10)
    assert ranking.top == []
    assert ranking.unpriced == {WETH: 1}


def test_a_market_whose_size_cannot_be_read_is_counted(chain):
    chain.supply(mid(1), 10**6)
    candidates = [MarketCandidate(mid(1), USDC), MarketCandidate(mid(2), USDC)]
    ranking = rank_markets(EvmReader(chain, 1, 100), MORPHO, candidates, first=10)
    assert ranking.top == [mid(1)]
    assert ranking.unread == 1


def test_equal_sizes_rank_in_a_stable_order(chain):
    for n in (3, 1, 2):
        chain.supply(mid(n), 10**6)
    candidates = [MarketCandidate(mid(n), USDC) for n in (3, 1, 2)]
    ranking = rank_markets(EvmReader(chain, 1, 100), MORPHO, candidates, first=3)
    assert ranking.top == [mid(1), mid(2), mid(3)]


def test_vaults_are_ranked_by_total_assets(chain):
    small, large = "0x" + "a1" * 20, "0x" + "a2" * 20
    chain.set(small, "totalAssets()", words(10**6))
    chain.set(large, "totalAssets()", words(10**18))  # 1 WETH = $2,000
    candidates = [VaultCandidate(small, USDC), VaultCandidate(large, WETH)]
    ranking = rank_vaults(EvmReader(chain, 1, 100), candidates, first=1)
    assert ranking.top == [large]
    assert ranking.ranked == 2


def test_a_chain_without_feeds_ranks_nothing(chain):
    ranking = rank_markets(EvmReader(chain, 10, 100), MORPHO, [MarketCandidate(mid(1), USDC)], 5)
    assert ranking.top == []
    assert ranking.unpriced == {USDC: 1}
