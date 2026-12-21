"""Read one live Morpho market per chain, and discover the largest ones. Needs ``E2E_LIVE=1`` and an RPC URL per chain.

Skips loudly otherwise: the pull-request suite never depends on a public node.
"""

import os

import pytest

from riskdesk.adapters.jsonrpc import JsonRpc
from riskdesk.adapters.market_quote import read_market_quote
from riskdesk.adapters.morpho_api import MorphoApi
from riskdesk.adapters.morpho_discovery import rank_markets, rank_vaults
from riskdesk.adapters.token_backing import BackingReader
from riskdesk.adapters.token_control import ControlReader
from riskdesk.adapters.token_supply import DAY, read_token_supply
from riskdesk.app.services import morpho_at
from riskdesk.checks.backing import check_backing
from riskdesk.checks.control import check_control
from riskdesk.checks.exit import check_exit
from riskdesk.checks.supply import check_supply

pytestmark = pytest.mark.e2e_live

# USDC/cbBTC on Ethereum and on Base: large, listed, Chainlink-priced.
LIVE_MARKETS = {
    1: "0x64d65c9a2d91c36d56fbc42d69e979335320169b3df63bf92789e2c8883fcc64",
    8453: "0x9103c3b4e834476c9a62ea009ba2c884ee42e94e6e314a26f04d312434191836",
}


@pytest.mark.parametrize("chain_id", sorted(LIVE_MARKETS))
def test_read_a_live_market(chain_id):
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to read from a public chain")
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        pytest.skip(f"live test: set RISKDESK_RPC_URL_{chain_id} to an archive-capable RPC URL")
    reader = morpho_at(JsonRpc(url, timeout=30), chain_id)
    market = reader.market(LIVE_MARKETS[chain_id])
    assert market.loan_token.symbol.value == "USDC"
    assert market.collateral_token.symbol.value == "cbBTC"
    assert market.oracle.kind in {"morpho_chainlink_v1", "morpho_chainlink_v2"}
    assert market.irm.kind == "adaptive_curve"
    assert int(market.state.total_supply_assets.value or 0) > 0
    assert reader.evm.requests < 100
    exit_report = check_exit(market)
    assert 0 < exit_report.utilization_bps <= 10_000
    assert exit_report.liquidation_incentive_bps == 438  # LLTV 86%


@pytest.mark.parametrize("chain_id", sorted(LIVE_MARKETS))
def test_read_who_controls_a_live_collateral_token(chain_id):
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to read from a public chain")
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        pytest.skip(f"live test: set RISKDESK_RPC_URL_{chain_id} to an RPC URL")
    reader = morpho_at(JsonRpc(url, timeout=30), chain_id)
    market = reader.market(LIVE_MARKETS[chain_id])
    before = reader.evm.requests
    control = ControlReader(reader.evm).token(market.collateral_token.address)
    assert control.proxy.kind != "not_detected"
    assert {"proxy_admin", "owner"} <= {c.role for c in control.controllers}
    report = check_control(market, control)
    assert report.control == "read" and report.control_block == market.block
    assert len(report.controllers) == len(control.controllers)
    assert reader.evm.requests - before < 60


# wstETH on Ethereum wraps stETH; cbETH on Base is an OP Stack bridged token.
LIVE_BACKINGS = {
    1: ("0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0", ["wrapper", "end"], []),
    8453: ("0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22", ["end"], ["op_standard"]),
}


@pytest.mark.parametrize("chain_id", sorted(LIVE_BACKINGS))
def test_read_what_backs_a_live_token(chain_id):
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to read from a public chain")
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        pytest.skip(f"live test: set RISKDESK_RPC_URL_{chain_id} to an RPC URL")
    token, kinds, bridges = LIVE_BACKINGS[chain_id]
    reader = morpho_at(JsonRpc(url, timeout=30), chain_id)
    backing = BackingReader(reader.evm).token(token)
    assert [layer.kind for layer in backing.layers] == kinds
    assert [b.kind for b in backing.layers[0].bridges] == bridges
    market = reader.market(LIVE_MARKETS[chain_id])
    served = market.collateral_token.model_copy(update={"address": token})
    report = check_backing(market.model_copy(update={"collateral_token": served}), backing)
    assert report.backing == "read" and report.depth == len(kinds) - 1


def test_read_a_day_of_mints_and_burns_of_a_live_collateral_token():
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to read from a public chain")
    url = os.environ.get("RISKDESK_RPC_URL_1")
    if not url:
        pytest.skip("live test: set RISKDESK_RPC_URL_1 to an RPC URL")
    reader = morpho_at(JsonRpc(url, timeout=30), 1)
    market = reader.market(LIVE_MARKETS[1])
    before = reader.evm.requests
    supply = read_token_supply(reader.evm, market.collateral_token.address)
    assert DAY - 600 < supply.block_timestamp - supply.from_timestamp < DAY + 600
    assert int(supply.total_supply.value or 0) > 0 and reader.evm.requests - before < 30
    report = check_supply(market, supply)
    assert report.supply == "read" and report.mints == supply.mints.count


@pytest.mark.parametrize("chain_id", sorted(LIVE_MARKETS))
def test_quote_the_sale_of_a_live_markets_collateral(chain_id):
    """cbBTC sells for USDC on Uniswap v3 on both chains: the smallest sale has an answer."""
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to read from a public chain")
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        pytest.skip(f"live test: set RISKDESK_RPC_URL_{chain_id} to an RPC URL")
    reader = morpho_at(JsonRpc(url, timeout=30), chain_id)
    market = reader.market(LIVE_MARKETS[chain_id])
    before = reader.evm.requests
    quote = read_market_quote(reader.evm, market.market_id)
    assert reader.evm.requests - before < 150
    assert (quote.collateral_token, quote.loan_token) == (
        market.collateral_token.address,
        market.loan_token.address,
    )
    smallest = quote.quotes[0]
    assert smallest.route and int(smallest.amount_out or 0) > int(smallest.oracle_value) // 2
    report = check_exit(market, quote=quote)
    assert report.quote_block == quote.block and len(report.sales) == 3
    assert report.sales[0].repays is not None


@pytest.mark.parametrize("chain_id", sorted(LIVE_MARKETS))
def test_discovery_ranks_a_known_large_market(chain_id):
    """The Morpho REST API lists candidates and the chain ranks them: no GraphQL involved."""
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to read from a public chain")
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        pytest.skip(f"live test: set RISKDESK_RPC_URL_{chain_id} to an RPC URL")
    reader = morpho_at(JsonRpc(url, timeout=30), chain_id)
    api = MorphoApi()
    markets = rank_markets(reader.evm, reader.morpho, api.listed_markets(chain_id), first=50)
    assert LIVE_MARKETS[chain_id] in markets.top
    assert len(markets.top) == 50
    assert markets.unread == 0
    # Most listed markets must be priced, or the ranking is not a ranking.
    assert markets.ranked * 4 >= markets.candidates * 3
    vaults = rank_vaults(reader.evm, api.vaults(chain_id), first=5)
    assert len(vaults.top) == 5
    assert reader.vault(vaults.top[0]).kind in {"metamorpho", "morpho_vault_v2"}
