"""The token backing reader: replayed recordings, and a hand-built chain for the edge cases."""

import json

import pytest

from riskdesk.adapters.evm import EvmReader, selector
from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.adapters.token_backing import MAX_LAYERS, MAX_QUEUE, BackingReader
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import TokenBacking, dumps
from tests.snapshots.record_tokens import BACKINGS, HERE, path_for, recording
from tests.unit.fake_chain import Chain, addr, word

pytestmark = pytest.mark.unit

TOKEN = addr(0x70)


def reader(chain: Chain) -> BackingReader:
    return BackingReader(EvmReader(chain, 1, 100))


def token(chain: Chain, address: str, **getters: object) -> str:
    return chain.contract(address, decimals__=word(18), totalSupply__=word(10**24), **getters)


def recorded(chain_id: int, address: str) -> TokenBacking:
    text = path_for(chain_id, address).with_suffix(".backing.json").read_text()
    return TokenBacking.model_validate_json(text)


@pytest.mark.parametrize(
    "chain_id,address", [b[:2] for b in BACKINGS], ids=[b[2].split(":")[0] for b in BACKINGS]
)
def test_replay_reproduces_the_recorded_document_byte_for_byte(chain_id, address):
    meta = json.loads(recording("backing", chain_id, address).read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    expected = path_for(chain_id, address).with_suffix(".backing.json").read_text()
    assert dumps(BackingReader(evm).token(address)) == expected


def test_every_listed_token_is_recorded_and_valid_against_the_schema():
    assert {path_for(c, t).with_suffix(".backing.json") for c, t, _ in BACKINGS} == set(
        HERE.glob("*/*.backing.json")
    )
    for path in HERE.glob("*/*.backing.json"):
        text = path.read_text()
        assert dumps(TokenBacking.model_validate_json(text)) == text


def test_the_recorded_chains_name_each_layer_and_how_it_was_found():
    pt = recorded(1, "0xd59836101ff3b1dfb1da95ba541a68ae3d5fd76e")
    assert [(layer.symbol, layer.kind, layer.via) for layer in pt.layers] == [
        ("PT-USD3-15JUL2027", "pendle_pt", "SY()"),
        ("SY-USD3", "pendle_sy", "yieldToken()"),
        ("USD3", "vault_share", "asset()"),
        ("USDC", "end", None),
    ]
    assert pt.layers[0].expiry == 1_815_609_600 and pt.layers[0].rate is None
    assert pt.layers[2].rate_call == "convertToAssets(uint256)" and not pt.truncated
    wsteth = recorded(1, "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0")
    assert wsteth.layers[0].rate_call == "stEthPerToken()"
    assert int(wsteth.layers[0].rate) > 10**18 and wsteth.layers[1].symbol == "stETH"


def test_the_recorded_bridged_tokens_name_their_bridges():
    [kbtc] = recorded(1, "0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98").layers
    assert [b.kind for b in kbtc.bridges] == ["layerzero"]
    [cbeth] = recorded(8453, "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22").layers
    [bridge] = cbeth.bridges
    assert (bridge.kind, bridge.address) == (
        "op_standard",
        "0x4200000000000000000000000000000000000010",
    )
    assert bridge.remote_token == "0xbe9895146f7af43049ca1c1ae358b0541ea49704"  # cbETH on L1


def test_a_metamorpho_vault_share_lists_the_markets_in_its_withdraw_queue():
    vault = recorded(1, "0xbeef01735c132ada46aa9aa4c54623caa92a64cb").layers[0]
    assert vault.kind == "vault_share" and len(vault.morpho_markets) == 11
    assert all(len(market) == 66 for market in vault.morpho_markets)


def test_a_token_no_getter_names_is_one_end_layer():
    chain = Chain()
    token(chain, TOKEN)
    document = reader(chain).token(TOKEN)
    [only] = document.layers
    assert (only.kind, only.underlying, only.bridges, only.morpho_markets) == (
        "end",
        None,
        [],
        None,
    )
    assert not document.truncated and document.cycle is None
    assert "asset()" in [e.call for e in only.evidence]


def test_a_vault_share_states_its_rate_for_one_whole_share():
    chain = Chain()
    token(chain, TOKEN, asset__=word(addr(2)), totalAssets__=word(5 * 10**24))
    chain.getters[(TOKEN, selector("convertToAssets(uint256)").hex())] = lambda data: word(
        int(data, 16) * 5
    )
    token(chain, addr(2))
    share, asset = reader(chain).token(TOKEN).layers
    assert (share.kind, share.via, share.underlying) == ("vault_share", "asset()", addr(2))
    assert (share.rate, share.total_assets) == (str(5 * 10**18), str(5 * 10**24))
    assert asset.kind == "end"


def test_a_standardized_yield_token_is_read_through_its_yield_token_not_its_asset():
    chain = Chain()
    info = word(0) + word(addr(3)) + word(18)
    token(chain, TOKEN, yieldToken__=word(addr(2)), asset__=word(addr(3)), assetInfo__=info)
    chain.contract(TOKEN, exchangeRate__=word(11 * 10**17))
    token(chain, addr(2), asset__=word(addr(3)))
    token(chain, addr(3))
    layers = reader(chain).token(TOKEN).layers
    assert [layer.kind for layer in layers] == ["pendle_sy", "vault_share", "end"]
    assert layers[0].rate_call == "exchangeRate()"
    # Without assetInfo() the same getter is a plain wrapper.
    plain = Chain()
    token(plain, TOKEN, yieldToken__=word(addr(2)))
    token(plain, addr(2))
    assert reader(plain).token(TOKEN).layers[0].kind == "wrapper"


def test_a_wrapper_with_no_known_rate_call_has_no_rate():
    chain = Chain()
    token(chain, TOKEN, underlying__=word(addr(2)))
    token(chain, addr(2))
    wrapper = reader(chain).token(TOKEN).layers[0]
    assert (wrapper.kind, wrapper.rate, wrapper.rate_call) == ("wrapper", None, None)


def test_a_cycle_stops_the_walk_and_is_named():
    chain = Chain()
    token(chain, addr(1), asset__=word(addr(2)))
    token(chain, addr(2), underlying__=word(addr(1)))
    document = reader(chain).token(addr(1))
    assert [layer.address for layer in document.layers] == [addr(1), addr(2)]
    assert document.cycle == addr(1) and not document.truncated


def test_a_token_that_names_itself_is_an_end_not_a_cycle():
    chain = Chain()
    token(chain, TOKEN, asset__=word(TOKEN))
    document = reader(chain).token(TOKEN)
    assert [layer.kind for layer in document.layers] == ["end"] and document.cycle is None


def test_the_walk_stops_at_the_layer_limit_and_says_it_was_cut():
    chain = Chain()
    for n in range(1, MAX_LAYERS + 3):
        token(chain, addr(n), underlying__=word(addr(n + 1)))
    document = reader(chain).token(addr(1))
    assert len(document.layers) == MAX_LAYERS and document.truncated
    assert document.layers[-1].underlying == addr(MAX_LAYERS + 1)


def test_bridges_are_told_apart_by_what_the_token_names():
    chain = Chain()
    token(chain, addr(1), endpoint__=word(addr(50)), token__=word(addr(1)))
    token(chain, addr(2), getCCIPAdmin__=word(addr(51)))
    token(chain, addr(3), bridge__=word(addr(52)))
    token(chain, addr(4), bridge__=word(addr(52)), remoteToken__=word(addr(53)))
    kinds = {n: [b.kind for b in reader(chain).layer(addr(n)).bridges] for n in (1, 2, 3, 4)}
    assert kinds == {1: ["layerzero"], 2: ["ccip"], 3: ["custom"], 4: ["op_standard"]}


def test_a_withdraw_queue_is_read_up_to_the_cap():
    chain = Chain()
    token(chain, TOKEN, asset__=word(addr(2)), withdrawQueueLength__=word(MAX_QUEUE + 5))
    chain.getters[(TOKEN, selector("withdrawQueue(uint256)").hex())] = lambda data: data
    token(chain, addr(2))
    markets = reader(chain).token(TOKEN).layers[0].morpho_markets
    assert len(markets) == MAX_QUEUE and markets[2] == "0x" + word(2)
