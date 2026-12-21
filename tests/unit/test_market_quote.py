"""The sale quote reader: replayed recordings, and a hand-built chain for the edge cases."""

import json

import pytest

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.jsonrpc import CallReverted, ReplayRpc
from riskdesk.adapters.market_quote import (
    FEES,
    GET_POOL,
    ORACLE_PRICE_SCALE,
    QUOTE,
    SIZES_BPS,
    UNISWAP_V3,
    read_market_quote,
)
from riskdesk.adapters.morpho import MORPHO_BLUE
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import MarketQuote, dumps
from tests.snapshots.record_quotes import HERE, MARKETS, path_for
from tests.unit.fake_chain import Chain, addr, word

pytestmark = pytest.mark.unit

FACTORY, QUOTER, HUBS = UNISWAP_V3[1]
WETH, USDC = HUBS[0], HUBS[1]
COLLATERAL, LOAN, ORACLE = addr(0xC0), addr(0x10A), addr(0x04AC)
MARKET = "0x" + "ab" * 32
BORROW = 1_000_000 * 10**6  # a 6-decimal loan token
PRICE = 2 * ORACLE_PRICE_SCALE * 10**6 // 10**18  # one 18-decimal collateral is worth 2 loan


def words(data: str) -> list[int]:
    return [int(data[i : i + 64], 16) for i in range(0, len(data), 64)]


def chain(
    pools: dict[tuple[str, str, int], int],
    borrow: int = BORROW,
    price: int = PRICE,
    loan: str = LOAN,
) -> Chain:
    """``pools`` maps (token in, token out, fee) to the units out per 1e6 units in.

    A pool answers in both directions of ``getPool`` but quotes only the direction given.
    A negative rate is a pool that reverts: it cannot fill the sale.
    """
    node = Chain()
    numbers = {key: addr(0x9000 + n) for n, key in enumerate(pools)}

    def get_pool(data: str) -> str:
        a, b, fee = words(data)
        for (token_in, token_out, tier), pool in numbers.items():
            if tier == fee and {int(token_in, 16), int(token_out, 16)} == {a, b}:
                return word(pool)
        return word(0)

    def quote(data: str) -> str:
        token_in, token_out, amount, fee, _limit = words(data)
        for (a, b, tier), rate in pools.items():
            if (int(a, 16), int(b, 16), tier) == (token_in, token_out, fee):
                if callable(rate):
                    rate = rate(amount)
                if rate < 0:
                    break
                return word(amount * rate // 10**6) + word(0) * 3
        raise CallReverted("eth_call: execution reverted")

    node.contract(FACTORY, **{GET_POOL: get_pool})
    node.contract(QUOTER, **{QUOTE: quote})
    node.contract(
        MORPHO_BLUE[1],
        **{
            "idToMarketParams(bytes32)": word(loan)
            + word(COLLATERAL)
            + word(ORACLE)
            + word(addr(0x1))
            + word(86 * 10**16),
            "market(bytes32)": word(borrow * 2) + word(0) + word(borrow) + word(0) * 3,
        },
    )
    node.contract(ORACLE, price__=word(price))
    return node


def read(node: Chain) -> MarketQuote:
    return read_market_quote(EvmReader(node, 1, 100), MARKET)


@pytest.mark.parametrize("chain_id,market_id", MARKETS, ids=[m[1][:18] for m in MARKETS])
def test_replay_reproduces_the_recorded_document_byte_for_byte(chain_id, market_id):
    base = path_for(chain_id, market_id)
    meta = json.loads(base.with_suffix(".quote.rpc.json").read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    expected = base.with_suffix(".quote.json").read_text()
    assert dumps(read_market_quote(evm, market_id)) == expected


def test_every_recorded_market_is_quoted_and_valid_against_the_schema():
    assert {path_for(c, m).with_suffix(".quote.json") for c, m in MARKETS} == set(
        HERE.glob("*/*.quote.json")
    )
    for path in HERE.glob("*/*.quote.json"):
        text = path.read_text()
        assert dumps(MarketQuote.model_validate_json(text)) == text


def test_the_recorded_quotes_name_the_pools_they_went_through():
    wbtc_usdc = "0x3a85e619751152991742810df6ec69ce473daef99e28a64ab2340d7b7ccfee49"
    quote = MarketQuote.model_validate_json(
        path_for(1, wbtc_usdc).with_suffix(".quote.json").read_text()
    )
    small, middle, _large = quote.quotes
    assert [swap.fee for swap in small.route] == [3_000]  # the direct 0.3% pool
    assert [swap.token_out for swap in middle.route] == [WETH, quote.loan_token]  # one hop
    assert middle.route[1].amount_in == middle.route[0].amount_out
    assert all(swap.evidence[0].raw for swap in middle.route)
    kbtc_rlusd = "0x15bb2a6af0c909eed19fb1f2ceeead34ecbdcba626de752c6b09389ee14eec32"
    none = MarketQuote.model_validate_json(
        path_for(1, kbtc_rlusd).with_suffix(".quote.json").read_text()
    )
    assert [q.amount_out for q in none.quotes] == [None, None, None]
    # kBTC has a pool into WBTC, and WBTC has none into RLUSD: one hop does not get there.
    assert [p.token_out for p in none.pools if p.token_in == none.collateral_token] == [HUBS[3]]
    assert not any(p.token_in == HUBS[3] for p in none.pools)


def test_sale_sizes_are_shares_of_the_borrow_at_the_oracle_price():
    quote = read(chain({(COLLATERAL, LOAN, 500): 2}))
    assert [q.size_bps for q in quote.quotes] == list(SIZES_BPS)
    first = quote.quotes[0]
    assert int(first.oracle_value) == BORROW * 10 // 10_000 == 1_000 * 10**6
    assert int(first.amount_in) == 500 * 10**18  # worth 1,000 loan at 2 loan each
    assert (quote.total_borrow_assets.value, quote.oracle_price.value) == (str(BORROW), str(PRICE))
    assert quote.hubs == list(HUBS) and (quote.factory, quote.quoter) == (FACTORY, QUOTER)


def test_the_best_fee_tier_of_the_direct_pair_wins():
    quote = read(chain({(COLLATERAL, LOAN, 500): 2, (COLLATERAL, LOAN, 3_000): 3}))
    assert {pool.fee for pool in quote.pools} == {500, 3_000}
    for sale in quote.quotes:
        assert [swap.fee for swap in sale.route] == [3_000]
        assert int(sale.amount_out) == int(sale.amount_in) * 3 // 10**6


def test_one_hop_through_a_hub_wins_when_it_returns_more():
    quote = read(
        chain({(COLLATERAL, LOAN, 500): 2, (COLLATERAL, WETH, 500): 10, (WETH, LOAN, 3_000): 10**6})
    )
    for sale in quote.quotes:
        assert [(s.token_in, s.token_out) for s in sale.route] == [(COLLATERAL, WETH), (WETH, LOAN)]
        assert sale.route[1].amount_in == sale.route[0].amount_out
        assert int(sale.amount_out) == int(sale.amount_in) * 10 // 10**6


def test_a_pool_that_cannot_fill_a_size_drops_out_for_that_size_only():
    limit = 600 * 10**18  # the direct pool reverts above this; the hop is worse but fills
    quote = read(
        chain(
            {
                (COLLATERAL, LOAN, 500): lambda amount: 5 if amount <= limit else -1,
                (COLLATERAL, USDC, 500): 2,
                (USDC, LOAN, 100): 10**6,
            }
        )
    )
    assert [len(sale.route) for sale in quote.quotes] == [1, 2, 2]


def test_a_hub_with_no_onward_pool_is_not_a_route():
    quote = read(chain({(COLLATERAL, WETH, 500): 10}))
    assert [sale.amount_out for sale in quote.quotes] == [None, None, None]
    assert [sale.route for sale in quote.quotes] == [[], [], []]
    assert len(quote.pools) == 1  # found, and listed, though it leads nowhere


def test_a_pool_that_quotes_nothing_is_no_answer():
    quote = read(chain({(COLLATERAL, LOAN, 500): 0}))
    assert [sale.amount_out for sale in quote.quotes] == [None, None, None]


def test_the_loan_token_is_never_its_own_hub():
    quote = read(chain({(COLLATERAL, USDC, 500): 2}, loan=USDC))
    assert USDC not in quote.hubs and len(quote.hubs) == len(HUBS) - 1
    assert [len(sale.route) for sale in quote.quotes] == [1, 1, 1]


def test_with_nothing_borrowed_or_no_price_there_is_no_sale_to_quote():
    assert read(chain({(COLLATERAL, LOAN, 500): 2}, borrow=0)).quotes == []
    unpriced = chain({(COLLATERAL, LOAN, 500): 2})
    del unpriced.getters[(ORACLE, next(k for a, k in unpriced.getters if a == ORACLE))]
    quote = read(unpriced)
    assert quote.quotes == [] and quote.oracle_price.status == "unknown"
    assert len(quote.pools) == 1


def test_every_pair_is_asked_in_every_fee_tier():
    node = chain({})
    asked: list[tuple[int, ...]] = []
    node.getters[(FACTORY, next(k for a, k in node.getters if a == FACTORY))] = lambda data: (
        asked.append(tuple(words(data))) or word(0)
    )
    quote = read(node)
    assert quote.pools == [] and len(asked) == (1 + 2 * len(HUBS)) * len(FEES)


def test_an_unknown_market_or_chain_is_refused():
    node = chain({})
    node.contract(MORPHO_BLUE[1], **{"idToMarketParams(bytes32)": word(0) * 5})
    with pytest.raises(LookupError, match="does not exist"):
        read(node)
    with pytest.raises(ValueError, match="no Uniswap v3 deployment"):
        read_market_quote(EvmReader(node, 10, 100), MARKET)
