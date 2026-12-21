"""The reader's behaviour on patterns it does not know, on a hand-built chain.

``FakeChain`` is a concrete stand-in for a node: it answers the calls it was given and
reverts every other ``eth_call``, which is what a real node does for an absent function.
"""

import pytest

from riskdesk.adapters.evm import EvmReader, selector
from riskdesk.adapters.jsonrpc import CallReverted
from riskdesk.adapters.morpho import MORPHO_BLUE, ZERO, MorphoReader

pytestmark = pytest.mark.unit

MORPHO = MORPHO_BLUE[1]
ORACLE = "0x" + "0a" * 20
TOKEN = "0x" + "70" * 20
MARKET_ID = "0x" + "ab" * 32


def word(n: int | str) -> str:
    if isinstance(n, str):
        return n.removeprefix("0x").rjust(64, "0")
    return n.to_bytes(32, "big").hex()


class FakeChain:
    def __init__(self, answers: dict[tuple[str, str], str], code: dict[str, str] | None = None):
        self.answers = {(to, selector(sig).hex()): "0x" + raw for (to, sig), raw in answers.items()}
        self.code = code or {}

    def call(self, method: str, params: list) -> object:
        if method == "eth_call":
            to, data = params[0]["to"], params[0]["data"]
            answer = self.answers.get((to, data[2:10]))
            if answer is None:
                raise CallReverted("eth_call: execution reverted")
            return answer
        if method == "eth_getStorageAt":
            return "0x" + "00" * 32
        if method == "eth_getCode":
            return self.code.get(params[0], "0x6000")
        raise AssertionError(f"unexpected {method}")


def reader(chain: FakeChain) -> MorphoReader:
    return MorphoReader(EvmReader(chain, chain_id=1, block=1))


def test_an_unknown_oracle_is_unknown_with_every_call_tried_as_evidence():
    chain = FakeChain({(ORACLE, "price()"): word(10**36)})
    oracle = reader(chain).oracle(ORACLE)
    assert oracle.kind == "unknown"
    assert oracle.price.value == str(10**36)
    assert oracle.fixed_price.status == "unknown"
    assert "V1 or V2" in (oracle.fixed_price.reason or "")
    tried = [e.call for e in oracle.fixed_price.evidence]
    assert {"SCALE_FACTOR()", "BASE_FEED_1()", "BASE_VAULT()", "VAULT()"} <= set(tried)
    assert all(e.error for e in oracle.fixed_price.evidence)


def test_a_v2_oracle_with_no_feeds_and_no_vaults_is_a_fixed_price():
    answers = {(ORACLE, "price()"): word(10**36), (ORACLE, "SCALE_FACTOR()"): word(10**36)}
    for getter in (
        "BASE_FEED_1",
        "BASE_FEED_2",
        "QUOTE_FEED_1",
        "QUOTE_FEED_2",
        "BASE_VAULT",
        "QUOTE_VAULT",
    ):
        answers[(ORACLE, f"{getter}()")] = word(0)
    for sample in ("BASE_VAULT_CONVERSION_SAMPLE", "QUOTE_VAULT_CONVERSION_SAMPLE"):
        answers[(ORACLE, f"{sample}()")] = word(1)
    oracle = reader(FakeChain(answers)).oracle(ORACLE)
    assert (oracle.kind, oracle.fixed_price.value) == ("morpho_chainlink_v2", True)
    assert oracle.feeds == [] and oracle.vaults == []
    assert "SCALE_FACTOR" in (oracle.fixed_price.reason or "")


def test_a_token_without_known_controls_is_unknown_not_safe():
    chain = FakeChain({(TOKEN, "decimals()"): word(18)})
    token = reader(chain).token(TOKEN)
    assert token.decimals.value == 18
    assert token.proxy.kind == "not_detected"
    assert token.proxy.implementation.status == "unknown"
    assert len(token.proxy.implementation.evidence) == 4  # two slots for each of two patterns
    assert (token.pausable.status, token.blacklist.status, token.owner.status) == ("unknown",) * 3
    assert [e.call for e in token.blacklist.evidence] == [
        "isBlacklisted(address)",
        "isBlackListed(address)",
    ]


def test_a_bytes32_symbol_is_read_as_text():
    # MKR-style: symbol() returns bytes32, which does not decode as an ABI string.
    chain = FakeChain({(TOKEN, "symbol()"): "4d4b52".ljust(64, "0")})
    symbol = reader(chain).token(TOKEN).symbol
    assert (symbol.status, symbol.value) == ("ok", "MKR")


def test_the_zero_address_is_no_token_at_all():
    token = reader(FakeChain({})).token(ZERO)
    assert token.symbol.status == "unknown" and token.symbol.reason == "zero address: no token"


def test_a_market_that_does_not_exist_is_an_error():
    chain = FakeChain({(MORPHO, "idToMarketParams(bytes32)"): word(0) * 5})
    with pytest.raises(LookupError, match="does not exist"):
        reader(chain).market(MARKET_ID)


def test_an_empty_market_has_zero_utilization():
    chain = FakeChain({(MORPHO, "market(bytes32)"): word(0) * 6})
    state = reader(chain).market_state(MARKET_ID)
    assert (state.utilization_wad.value, state.available_liquidity.value) == ("0", "0")
    assert state.utilization_wad.evidence[0].kind == "derived"


def test_a_chain_without_morpho_is_refused():
    with pytest.raises(ValueError, match="no Morpho Blue deployment"):
        MorphoReader(EvmReader(FakeChain({}), chain_id=5, block=1))


def string_word(text: str) -> str:
    raw = text.encode()
    return word(32) + word(len(raw)) + raw.hex().ljust(64, "0")


FEED = "0x" + "fe" * 20


def test_a_feed_that_does_not_name_pendle_is_not_asked_for_a_pool():
    chain = FakeChain({(FEED, "description()"): string_word("BTC / USD")})
    feed = reader(chain).feed("base_feed_1", FEED)
    assert feed.pool.status == "unknown"
    assert "does not name a Pendle oracle" in (feed.pool.reason or "")
    assert feed.pool.evidence == []


def test_a_pendle_feed_with_no_market_and_no_wrapped_oracle_is_unknown_with_evidence():
    # market() reverts and FakeChain's storage slot 0 is empty: nothing names the pool.
    chain = FakeChain({(FEED, "description()"): string_word("Pendle Chainlink-compatible Oracle")})
    feed = reader(chain).feed("base_feed_1", FEED)
    assert feed.pool.status == "unknown"
    assert "storage slot 0 holds no address" in (feed.pool.reason or "")
    assert [e.call for e in feed.pool.evidence][1] == "market()"


def test_a_pendle_market_that_does_not_answer_is_unknown_not_empty():
    pendle_market = "0x" + "9e" * 20
    chain = FakeChain(
        {
            (FEED, "description()"): string_word("Pendle Chainlink-compatible Oracle"),
            (FEED, "market()"): word(pendle_market),
            (FEED, "twapDuration()"): word(900),
        }
    )
    feed = reader(chain).feed("base_feed_1", FEED)
    assert feed.pool.status == "unknown"
    assert "did not answer readTokens()" in (feed.pool.reason or "")
