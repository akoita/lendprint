"""The stress runner's parts that need no chain: scenarios, the relay, encodings, borrowers."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import ClassVar

import httpx
import pytest
from pydantic import ValidationError

from riskdesk.adapters.evm import EvmReader, encode_args, keccak256, selector
from riskdesk.adapters.jsonrpc import CallReverted, JsonRpc, RpcError
from riskdesk.app.cli import main
from riskdesk.stress.fork import calldata, constant_oracle
from riskdesk.stress.positions import BORROW, read_borrowers
from riskdesk.stress.relay import Relay
from riskdesk.stress.runner import to_assets_down, to_assets_up
from riskdesk.stress.scenario import STANDARD, Scenario, built_in

pytestmark = pytest.mark.unit

MORPHO = "0x" + "bb" * 20
MARKET = "0x" + "11" * 32


def word(n: int) -> str:
    return n.to_bytes(32, "big").hex()


# ---------------------------------------------------------------- scenarios


def test_the_standard_scenarios_are_built_in():
    names = {scenario.name for scenario in built_in()}
    assert set(STANDARD) <= names
    assert "btc-december-2026" in names


def test_a_scenario_hash_follows_its_meaning_not_its_layout():
    one = Scenario.model_validate_json('{"name":"x","description":"d","price_change_bps":-2000}')
    two = Scenario.model_validate_json(
        '{"exit_liquidity_bps":10000, "price_change_bps":-2000,\n "description":"d","name":"x"}'
    )
    assert one.digest() == two.digest()
    assert one.digest() != one.model_copy(update={"price_change_bps": -2001}).digest()


@pytest.mark.parametrize(
    "field",
    [{"price_change_bps": 100}, {"price_change_bps": -10_000}, {"exit_liquidity_bps": 0}],
)
def test_a_scenario_outside_its_bounds_is_refused(field):
    with pytest.raises(ValidationError):
        Scenario(**{"name": "x", "description": "d", "price_change_bps": -1, **field})


def test_an_unknown_scenario_field_is_refused():
    with pytest.raises(ValidationError):
        Scenario.model_validate({"name": "x", "description": "d", "price_change_bps": -1, "y": 1})


# -------------------------------------------------------------------- relay


class Node:
    """An upstream node that counts what it is asked."""

    def __init__(self):
        self.asked: list[str] = []

    def call(self, method: str, params: list) -> object:
        self.asked.append(method)
        if method == "eth_getBalance":
            raise RpcError("eth_getBalance: HTTP 500 from https://node.example")
        if method == "eth_call":
            raise CallReverted("execution reverted")
        return "0x1"


def ask(url: str, method: str, params: list | None = None) -> dict:
    body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or []}
    return httpx.post(url, json=body).json()


def test_the_relay_forwards_reads_and_refuses_every_write():
    node = Node()
    with Relay(node) as relay:
        assert ask(relay.url, "eth_chainId") == {"jsonrpc": "2.0", "id": 7, "result": "0x1"}
        for method in ("eth_sendRawTransaction", "eth_sendTransaction", "personal_sign"):
            assert ask(relay.url, method, ["0x00"])["error"]["code"] == -32601
    assert node.asked == ["eth_chainId"]
    assert relay.refused == {
        "eth_sendRawTransaction": 1,
        "eth_sendTransaction": 1,
        "personal_sign": 1,
    }
    assert relay.lost() == relay.refused


def test_the_relay_asks_the_node_once_for_a_repeated_request():
    node = Node()
    with Relay(node) as relay:
        for _ in range(3):
            ask(relay.url, "eth_getStorageAt", ["0xaa", "0x0", "0x10"])
        ask(relay.url, "eth_getStorageAt", ["0xaa", "0x1", "0x10"])
        batch = [
            {
                "jsonrpc": "2.0",
                "id": i,
                "method": "eth_getStorageAt",
                "params": ["0xaa", "0x0", "0x10"],
            }
            for i in (1, 2)
        ]
        assert [item["id"] for item in httpx.post(relay.url, json=batch).json()] == [1, 2]
    assert relay.forwarded == 2 and len(node.asked) == 2


def test_the_relay_says_a_fork_transaction_is_not_on_the_chain():
    node = Node()
    with Relay(node) as relay:
        assert ask(relay.url, "eth_getTransactionReceipt", ["0x01"])["result"] is None
        assert ask(relay.url, "eth_getTransactionByHash", ["0x01"])["result"] is None
    assert node.asked == [] and relay.lost() == {}


def test_the_relay_reports_lost_answers_but_not_optional_methods():
    with Relay(Node()) as relay:
        assert "error" in ask(relay.url, "eth_getBalance", ["0xaa", "0x10"])
        assert ask(relay.url, "eth_call", [{}, "0x10"])["error"]["code"] == 3  # a revert
        assert "error" in ask(relay.url, "eth_getAccountInfo", ["0xaa", "0x10"])
    assert relay.lost() == {"eth_getBalance": 1}


# ---------------------------------------------------------------- encodings


def test_calldata_puts_a_trailing_bytes_argument_after_the_static_ones():
    data = calldata(
        "liquidate(address,uint256,bytes)", ["0x" + "aa" * 20, 5, 3 * 32], tail=bytes(32)
    )
    assert data[:4] == selector("liquidate(address,uint256,bytes)")
    assert data[4:] == encode_args(
        ["address", "uint256", "uint256"], ["0x" + "aa" * 20, 5, 96]
    ) + bytes(32)


def test_the_constant_oracle_returns_its_price_as_one_word():
    code = constant_oracle(42)
    assert code[0] == 0x7F and int.from_bytes(code[1:33], "big") == 42
    assert code[33:].hex() == "60005260206000f3"


def test_share_conversion_rounds_like_morpho():
    # Virtual shares 1e6 and virtual assets 1, as in Morpho's SharesMathLib.
    assert to_assets_up(1_000_000, 0, 0) == 1
    assert to_assets_down(10**6 + 1, 99, 10**8 - 10**6) == 1
    assert to_assets_up(10**6 + 1, 99, 10**8 - 10**6) == 2


# ---------------------------------------------------------------- borrowers


class MarketNode:
    """A node with one market created at ``created`` and three addresses that borrowed."""

    created = 1_234
    owes: ClassVar[dict[str, int]] = {"0x" + "a1" * 20: 5, "0x" + "a2" * 20: 0, "0x" + "a3" * 20: 9}

    def __init__(self):
        self.log_ranges: list[tuple[int, int]] = []

    def call(self, method: str, params: list) -> object:
        if method == "eth_getLogs":
            query = params[0]
            assert query["topics"] == [BORROW, MARKET]
            first, last = int(query["fromBlock"], 16), int(query["toBlock"], 16)
            self.log_ranges.append((first, last))
            return [
                {"topics": [BORROW, MARKET, "0x" + "00" * 12 + who[2:], "0x" + "00" * 32]}
                for i, who in enumerate(self.owes)
                if first <= self.created + 100 * i <= last
            ]
        assert method == "eth_call"
        data, block = params[0]["data"], int(params[1], 16)
        if data.startswith("0x" + selector("market(bytes32)").hex()):
            return "0x" + word(0) * 4 + word(1 if block >= self.created else 0) + word(0)
        who = "0x" + data[-40:]
        return "0x" + word(0) + word(self.owes[who]) + word(1)

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        return [self.call(method, params) for method, params in calls]


def test_borrowers_are_read_from_the_creation_block_and_only_those_who_owe_are_kept():
    node = MarketNode()
    found = read_borrowers(
        EvmReader(node, 1, 2_000), MORPHO, MARKET.upper().replace("X", "x"), step=300
    )
    assert found.from_block == 1_234 and found.to_block == 2_000
    assert node.log_ranges == [(1_234, 1_533), (1_534, 1_833), (1_834, 2_000)]
    assert found.ever == 3
    assert found.borrowers == ["0x" + "a1" * 20, "0x" + "a3" * 20]


def test_a_market_that_does_not_exist_at_the_block_is_an_error():
    with pytest.raises(LookupError):
        read_borrowers(EvmReader(MarketNode(), 1, 1_000), MORPHO, MARKET)


def test_the_borrow_topic_is_the_event_signature():
    assert (
        BORROW == "0x" + keccak256(b"Borrow(bytes32,address,address,address,uint256,uint256)").hex()
    )


# ------------------------------------------------------------ rate limiting


def test_requests_a_metered_node_leaves_out_of_a_batch_are_sent_again():
    posts: list[list[int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        posts.append([item["id"] for item in body])
        if len(posts) == 1:  # one answered, one rate-limited, one missing
            answers = [
                {"jsonrpc": "2.0", "id": body[0]["id"], "result": "0xa"},
                {
                    "jsonrpc": "2.0",
                    "id": body[1]["id"],
                    "error": {"code": -32005, "message": "slow"},
                },
            ]
        else:
            answers = [{"jsonrpc": "2.0", "id": item["id"], "result": "0xb"} for item in body]
        return httpx.Response(200, json=answers)

    waits: list[float] = []
    rpc = JsonRpc(
        "https://node.example/v3/key",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=waits.append,
        backoff=(2.0,),
    )
    assert rpc.batch([("eth_chainId", [])] * 3) == ["0xa", "0xb", "0xb"]
    assert len(posts) == 2 and posts[1] == posts[0][1:] and waits == [2.0]


def test_a_large_batch_a_metered_node_refuses_is_sent_again_two_requests_at_a_time():
    """Seen on a metered archive node: a batch over its per-second budget gets no answer
    at all, however often it is sent whole, while two requests at a time pass."""
    posts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        posts.append(len(body))
        if len(body) > 2:
            refused = {"code": -32005, "message": "Too Many Requests"}
            return httpx.Response(200, json=[refused for _ in body])
        return httpx.Response(
            200, json=[{"jsonrpc": "2.0", "id": item["id"], "result": "0xb"} for item in body]
        )

    waits: list[float] = []
    rpc = JsonRpc(
        "https://node.example/v3/key",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=waits.append,
        backoff=(2.0,),
    )
    assert rpc.batch([("eth_chainId", [])] * 7) == ["0xb"] * 7
    assert posts == [7, 2, 2, 2, 1] and waits == [2.0]


# ---------------------------------------------------------------------- CLI

RUN = ["stress", MARKET, "--chain-id", "1", "--block", "5", "--out"]


def test_stress_without_a_node_or_a_recording_exits_2(tmp_path, monkeypatch, capsys):
    for name in ("RISKDESK_RPC_URL", "RISKDESK_RPC_URL_1"):
        monkeypatch.delenv(name, raising=False)
    assert main([*RUN, str(tmp_path)]) == 2
    assert "--replay" in capsys.readouterr().err


def test_stress_with_an_unreadable_scenario_or_recording_exits_3(tmp_path, capsys):
    assert main([*RUN, str(tmp_path), "--scenario", str(tmp_path / "none.json")]) == 3
    assert "scenario" in capsys.readouterr().err
    assert main([*RUN, str(tmp_path), "--replay", str(tmp_path / "none.json")]) == 3
    assert "recording" in capsys.readouterr().err


# --------------------------------------------------------------- hand check

STORED = Path(__file__).resolve().parents[1] / "snapshots" / "stress" / "1-26495642"
WAD = 10**18
PRICE_SCALE = 10**36


@pytest.mark.parametrize("path", sorted(STORED.glob("stress-*.json")), ids=lambda p: p.stem[-20:])
def test_the_stored_results_agree_with_morpho_arithmetic_done_apart(path):
    """Recompute, with fractions and none of the runner's code, what each result states."""
    result = json.loads(path.read_text())
    change = result["scenario"]["price_change_bps"]
    before, price = int(result["oracle_price_before"]), int(result["oracle_price_after"])
    assert price == before * (10_000 + change) // 10_000
    lltv = Fraction(int(result["lltv"]), WAD)
    # Morpho: the incentive is 1 / (1 - 0.3 * (1 - LLTV)), at most 1.15.
    incentive = min(Fraction(115, 100), 1 / (1 - Fraction(3, 10) * (1 - lltv)))
    assert abs(Fraction(int(result["liquidation_incentive_factor"]), WAD) - incentive) < Fraction(
        1, 10**15
    )

    for item in result["left_unhealthy"]:
        value = Fraction(int(item["collateral"]) * price, PRICE_SCALE)
        assert int(item["collateral_value"]) == int(value)
        assert int(item["debt"]) > value * lltv  # it is unhealthy
        assert int(item["shortfall"]) == max(0, int(item["debt"]) - int(value))
    for item in result["liquidations"]:
        assert int(item["debt"]) > Fraction(int(item["collateral"]) * price, PRICE_SCALE) * lltv
        # What the liquidator repays is what it seizes, at the oracle price, less the incentive.
        owed = Fraction(int(item["seized_assets"]) * price, PRICE_SCALE) / incentive
        # Morpho rounds the seized amount to a whole unit of collateral: allow one unit.
        assert abs(int(item["repaid_assets"]) - owed) <= Fraction(price, PRICE_SCALE) + 2
        assert int(item["profit"]) == int(item["sale_proceeds"]) - int(item["repaid_assets"])

    totals = result["totals"]
    bad = int(totals["bad_debt_realised"]) + int(totals["shortfall_unrealised"])
    assert int(totals["bad_debt_total"]) == bad
    stated = Fraction(totals["bad_debt_total_bps_of_supply"])
    exact = Fraction(bad * 10_000, int(result["before"]["supply_assets"]))
    assert 0 <= exact - stated < Fraction(1, 100)
