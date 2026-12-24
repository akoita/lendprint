"""The token supply reader: replayed recordings, and a hand-built node for the edge cases."""

import itertools
import json

import pytest

from riskdesk.adapters.evm import EvmReader, selector
from riskdesk.adapters.jsonrpc import CallReverted, ReplayRpc, RpcError
from riskdesk.adapters.token_supply import (
    CHUNK,
    DAY,
    MIN_CHUNK,
    TOP,
    TRANSFER,
    ZERO_TOPIC,
    read_token_supply,
)
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import TokenSupply, dumps
from tests.snapshots.record_tokens import HERE, SUPPLIES, path_for, recording
from tests.unit.fake_chain import addr, word

pytestmark = pytest.mark.unit

TOKEN = addr(0x70)
HEAD = 1_000_000
BLOCK_TIME = 12


def topic(address: str) -> str:
    return "0x" + word(address)


def transfer(block: int, sender: str, receiver: str, amount: int, n: int = 0) -> dict:
    return {
        "blockNumber": hex(block),
        "transactionHash": "0x" + word(block * 1_000 + n),
        "topics": [TRANSFER, topic(sender), topic(receiver)],
        "data": "0x" + word(amount),
    }


class Node:
    """A node with one token: its Transfer logs, a fixed block time and a result cap."""

    def __init__(self, logs: list[dict], max_range: int = 10**9, supply: int = 10**24):
        self.logs, self.max_range, self.supply = logs, max_range, supply
        self.ranges: list[tuple[int, int]] = []

    def call(self, method: str, params: list) -> object:
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(1_800_000_000 + int(params[0], 16) * BLOCK_TIME)}
        if method == "eth_getLogs":
            query = params[0]
            first, last = int(query["fromBlock"], 16), int(query["toBlock"], 16)
            if last - first + 1 > self.max_range:
                raise RpcError("eth_getLogs: exceed maximum block range")
            self.ranges.append((first, last))
            wanted = query["topics"]
            return [
                log
                for log in self.logs
                if first <= int(log["blockNumber"], 16) <= last
                and all(w is None or w == t for w, t in zip(wanted, log["topics"], strict=False))
            ]
        assert method == "eth_call", method
        data = params[0]["data"][2:10]
        if data == selector("totalSupply()").hex():
            return "0x" + word(self.supply)
        if data == selector("decimals()").hex():
            return "0x" + word(18)
        raise CallReverted("eth_call: execution reverted")


def read(node: Node, seconds: int = DAY) -> TokenSupply:
    return read_token_supply(EvmReader(node, 1, HEAD), TOKEN, seconds)


@pytest.mark.parametrize(
    "chain_id,token", [s[:2] for s in SUPPLIES], ids=[s[2].split(":")[0] for s in SUPPLIES]
)
def test_replay_reproduces_the_recorded_document_byte_for_byte(chain_id, token):
    meta = json.loads(recording("supply", chain_id, token).read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    expected = path_for(chain_id, token).with_suffix(".supply.json").read_text()
    assert dumps(read_token_supply(evm, token)) == expected


def test_every_listed_token_is_recorded_and_valid_against_the_schema():
    assert {path_for(c, t).with_suffix(".supply.json") for c, t, _ in SUPPLIES} == set(
        HERE.glob("*/*.supply.json")
    )
    for path in HERE.glob("*/*.supply.json"):
        text = path.read_text()
        assert dumps(TokenSupply.model_validate_json(text)) == text


def test_the_window_is_turned_into_blocks_from_the_measured_block_time():
    document = read(Node([]))
    assert document.block - document.from_block == DAY // BLOCK_TIME
    assert document.block_timestamp - document.from_timestamp == DAY
    assert (document.mints.count, document.mints.total, document.mints.largest) == (0, "0", [])


def test_mints_and_burns_are_told_apart_and_ordinary_transfers_left_out():
    logs = [
        transfer(HEAD - 10, addr(0), addr(1), 500),
        transfer(HEAD - 9, addr(0), addr(2), 300),
        transfer(HEAD - 8, addr(1), addr(2), 9_999),  # not a supply change
        transfer(HEAD - 7, addr(2), addr(0), 100),
        transfer(HEAD - DAY, addr(0), addr(3), 10**9),  # before the window
    ]
    document = read(Node(logs))
    assert (document.mints.count, document.mints.total) == (2, "800")
    assert (document.burns.count, document.burns.total) == (1, "100")
    assert [(e.account, e.amount) for e in document.mints.largest] == [
        (addr(1), "500"),
        (addr(2), "300"),
    ]
    assert document.burns.largest[0].account == addr(2)  # whose tokens were burned
    assert document.burns.largest[0].block == HEAD - 7


def test_only_the_largest_events_are_kept_but_all_are_counted():
    logs = [transfer(HEAD - n, addr(0), addr(1), n, n) for n in range(1, 21)]
    mints = read(Node(logs)).mints
    assert (mints.count, mints.total, len(mints.largest)) == (20, str(sum(range(1, 21))), TOP)
    assert [e.amount for e in mints.largest] == ["20", "19", "18", "17", "16"]


def test_a_transfer_with_a_fourth_topic_is_not_a_supply_change():
    nft = transfer(HEAD - 5, addr(0), addr(1), 7)
    nft["topics"].append("0x" + word(7))
    nft["data"] = "0x"
    assert read(Node([nft])).mints.count == 0


def test_a_refused_range_is_halved_until_the_node_accepts_it():
    logs = [transfer(HEAD - n * 700, addr(0), addr(1), 1, n) for n in range(1, 10)]
    node = Node(logs, max_range=CHUNK // 4)
    document = read(node)
    assert document.mints.count == 9
    assert max(last - first + 1 for first, last in node.ranges) <= CHUNK // 4
    covered = sorted(set(node.ranges))
    assert covered[0][0] == document.from_block and covered[-1][1] == HEAD
    assert all(a[1] + 1 == b[0] for a, b in itertools.pairwise(covered))


def test_a_node_that_refuses_small_ranges_fails_the_read_instead_of_leaving_a_hole():
    with pytest.raises(RpcError, match="refused Transfer logs"):
        read(Node([], max_range=MIN_CHUNK // 2))


def test_the_query_names_the_zero_address_as_sender_then_as_receiver():
    node = Node([transfer(HEAD - 1, addr(0), addr(1), 1)])
    read(node)
    assert ZERO_TOPIC == topic(addr(0)) and len(node.ranges) == 2
