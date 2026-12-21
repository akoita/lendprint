"""`riskdesk verify`: every evidence read made again, against recorded and hand-built chains."""

import json
from pathlib import Path

import pytest

from riskdesk.adapters.evm import EvmReader, keccak256, selector
from riskdesk.adapters.jsonrpc import ReplayRpc, RpcError
from riskdesk.adapters.morpho import evidence, observed
from riskdesk.verify import plan, verify
from tests.unit.fake_chain import Chain, addr, word

pytestmark = pytest.mark.unit

MORPHO = Path(__file__).resolve().parents[1] / "snapshots" / "morpho"
RECORDINGS = sorted(MORPHO.glob("*/*.rpc.json"))
CHAIN_ID, BLOCK = 1, 100
TOKEN, HOLDER, NOBODY = addr(0x70), addr(0xA1), addr(0xDEAD)


class Node:
    """A node for one chain id over any transport that lacks ``eth_chainId``."""

    def __init__(self, inner, chain_id: int):
        self.inner, self.chain_id, self.requests = inner, chain_id, 0

    def call(self, method: str, params: list) -> object:
        if method == "eth_chainId":
            return hex(self.chain_id)
        self.requests += 1
        return self.inner.call(method, params)


def _recorded(recording: Path) -> tuple[dict, dict, str]:
    meta = json.loads(recording.read_text())
    expected = recording.with_name(recording.name.replace(".rpc.json", ".expected.json"))
    return meta, json.loads(expected.read_text()), expected.name


def _run(document: object, node, name: str = "doc"):
    return verify(plan({name: document}), lambda chain_id: node)


def _first_call(document: dict, **wanted: object) -> dict:
    """The first evidence record in ``document`` with these fields."""
    found: list[dict] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if "call" in node and all(node.get(k) == v for k, v in wanted.items()):
                found.append(node)
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(document)
    assert found, f"no evidence with {wanted}"
    return found[0]


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda p: p.name.removesuffix(".rpc.json"))
def test_every_recorded_document_verifies_against_its_recording(recording):
    meta, document, name = _recorded(recording)
    result = _run(document, Node(ReplayRpc(meta["requests"]), meta["chain_id"]), name)
    assert result.exit_code == 0, result.to_json()
    assert result.matched == len(result.plan.calls) > 0
    assert not result.plan.inconsistent


def test_a_changed_raw_answer_is_a_mismatch_that_names_the_call():
    meta, document, name = _recorded(RECORDINGS[0])
    cite = _first_call(document, kind="eth_call", call="decimals()")
    recorded = cite["raw"]
    cite["raw"] = "0x" + word(7)
    result = _run(document, Node(ReplayRpc(meta["requests"]), meta["chain_id"]), name)
    assert result.exit_code == 1
    listed = result.to_json()["mismatches"]
    assert {row["call"] for row in listed} == {"decimals()"}
    row = listed[0]
    assert row["pointer"].startswith(name + "#/") and row["address"] == cite["address"]
    assert row["calldata"] == "0x" + selector("decimals()").hex()
    assert recorded in row["detail"] and cite["raw"] in row["detail"]
    assert (row["chain_id"], row["block"]) == (meta["chain_id"], meta["block"])


def test_a_changed_value_is_caught_without_a_node():
    _, document, name = _recorded(RECORDINGS[0])
    assert not plan({name: document}).inconsistent
    document["lltv"]["value"] = str(int(document["lltv"]["value"]) + 1)
    todo = plan({name: document})
    assert [d.pointer for d in todo.inconsistent] == [name + "#/lltv/value"]
    assert verify(todo, lambda chain_id: None).exit_code == 1  # a difference outranks a failure


def test_a_read_that_cannot_be_made_is_a_failure_not_a_match():
    meta, document, name = _recorded(RECORDINGS[0])
    todo = plan({name: document})
    no_node = verify(todo, lambda chain_id: None)
    assert no_node.exit_code == 3 and len(no_node.failed) == len(todo.calls)
    assert "no RPC endpoint for chain" in no_node.failed[0].detail

    other_chain = _run(document, Node(ReplayRpc(meta["requests"]), 5), name)
    assert other_chain.exit_code == 3
    assert "serves chain 5" in other_chain.failed[0].detail

    not_recorded = _run(document, Node(ReplayRpc(meta["requests"][:3]), meta["chain_id"]), name)
    assert not_recorded.exit_code == 3
    assert not_recorded.matched + len(not_recorded.failed) == len(todo.calls)
    assert len(not_recorded.failed) > not_recorded.matched


def test_one_failing_read_does_not_hide_the_others():
    chain = Chain()
    chain.contract(TOKEN, decimals__=word(18), totalSupply__=word(5))
    evm = EvmReader(chain, CHAIN_ID, BLOCK)
    document = {
        "chain_id": CHAIN_ID,
        "block": BLOCK,
        "decimals": observed(evm.call(TOKEN, "decimals()", ["uint8"])).model_dump(),
        "supply": observed(evm.call(TOKEN, "totalSupply()", ["uint256"])).model_dump(),
    }

    class Flaky(Chain):
        def call(self, method: str, params: list) -> object:
            if method == "eth_call" and params[0]["data"] == "0x" + selector("decimals()").hex():
                raise RpcError("eth_call: HTTP 503")
            return chain.call(method, params)

    result = _run(document, Node(Flaky(), CHAIN_ID))
    assert (result.matched, len(result.failed), result.exit_code) == (1, 1, 3)
    assert result.failed[0].call == "decimals()"


def _hand_built() -> tuple[Chain, dict]:
    """A document with each kind of evidence the readers write, read from a fake chain."""
    chain = Chain()
    chain.contract(TOKEN, b"\x60\x80\x60\x40", decimals__=word(18))
    chain.slots[(TOKEN, "0x01")] = word(HOLDER)
    chain.allowed[(TOKEN, selector("mint(address,uint256)").hex())] = {HOLDER}
    evm = EvmReader(chain, CHAIN_ID, BLOCK)
    granted = {
        "kind": "derived",
        "address": TOKEN,
        "call": "RoleGranted(bytes32,address,address)",
        "args": ["0x" + word(9), HOLDER, "block 42"],
        "raw": "0x" + "ab" * 32,
        "error": None,
    }
    document = {
        "chain_id": CHAIN_ID,
        "block": BLOCK,
        "decimals": observed(evm.call(TOKEN, "decimals()", ["uint8"])).model_dump(),
        "paused": observed(evm.call(TOKEN, "paused()", ["bool"])).model_dump(),
        "slot": observed(evm.storage(TOKEN, "0x01")).model_dump(),
        "code_hash": observed(evm.code_hash(TOKEN)).model_dump(),
        "no_code": observed(evm.code_hash(NOBODY)).model_dump(),
        "can_mint": [
            evidence(evm.simulate(HOLDER, TOKEN, "mint(address,uint256)", [HOLDER, 1])),
            evidence(evm.simulate(NOBODY, TOKEN, "mint(address,uint256)", [HOLDER, 1])),
        ],
        "roles": [granted],
        "why": {"kind": "derived", "call": "paused() answers a bool", "args": []},
    }
    document["can_mint"] = [e.model_dump() for e in document["can_mint"]]
    return chain, document


class WithReceipts:
    """The fake chain, plus the receipt of the transaction that granted the role."""

    def __init__(self, chain: Chain, logs: list[dict]):
        self.chain, self.logs = chain, logs

    def call(self, method: str, params: list) -> object:
        if method == "eth_getTransactionReceipt":
            return {"logs": self.logs} if params == ["0x" + "ab" * 32] else None
        return self.chain.call(method, params)


def _role_log(member: str = HOLDER, block: int = 42) -> dict:
    return {
        "address": TOKEN,
        "blockNumber": hex(block),
        "topics": [
            "0x" + keccak256(b"RoleGranted(bytes32,address,address)").hex(),
            "0x" + word(9),
            "0x" + word(member),
            "0x" + word(NOBODY),
        ],
    }


def test_every_kind_of_evidence_is_read_again():
    chain, document = _hand_built()
    result = _run(document, Node(WithReceipts(chain, [_role_log()]), CHAIN_ID))
    assert result.exit_code == 0, result.to_json()
    # decimals, the paused() revert, a slot, code, no code, two simulated mints, one event.
    assert result.matched == 8
    assert result.plan.not_reexecuted == {"derived": 1}
    assert document["code_hash"]["value"] == "0x" + keccak256(b"\x60\x80\x60\x40").hex()


@pytest.mark.parametrize(
    ("change", "call", "detail"),
    [
        (lambda c: c.contract(TOKEN, b"\x60\x80\x60\x40", paused__=word(0)), "paused()", "revert"),
        (lambda c: c.slots.update({(TOKEN, "0x01"): word(NOBODY)}), "storage[0x01]", "the node"),
        (lambda c: c.contract(TOKEN, b"\x60\x01"), "eth_getCode", "the code hash is"),
        (lambda c: c.codes.pop(TOKEN), "eth_getCode", "has no code"),
        (lambda c: c.contract(NOBODY), "eth_getCode", "the document records none"),
        (
            lambda c: c.allowed.update({(TOKEN, selector("mint(address,uint256)").hex()): set()}),
            "mint(address,uint256)",
            "the call reverts",
        ),
    ],
    ids=["revert-gone", "slot", "code-changed", "code-gone", "code-appeared", "mint-refused"],
)
def test_a_chain_that_differs_from_the_document_is_a_mismatch(change, call, detail):
    chain, document = _hand_built()
    change(chain)
    result = _run(document, Node(WithReceipts(chain, [_role_log()]), CHAIN_ID))
    assert result.exit_code == 1
    assert call in {d.call for d in result.mismatched}
    assert any(detail in d.detail for d in result.mismatched if d.call == call)


@pytest.mark.parametrize(
    "logs",
    [[], [_role_log(member=NOBODY)], [_role_log(block=43)]],
    ids=["no-log", "other-member", "other-block"],
)
def test_an_event_that_is_not_in_its_transaction_is_a_mismatch(logs):
    chain, document = _hand_built()
    result = _run(document, Node(WithReceipts(chain, logs), CHAIN_ID))
    assert [d.call for d in result.mismatched] == ["RoleGranted(bytes32,address,address)"]


def _history(rounds: list[tuple[int, int, int]]) -> tuple[Chain, dict]:
    feed = addr(0xFEED)
    by_id = {r[0]: r for r in rounds}

    def get_round(data: str) -> str:
        round_id, answer, updated = by_id[int(data, 16)]
        return word(round_id) + word(answer) + word(updated) + word(updated) + word(round_id)

    chain = Chain()
    chain.contract(feed, **{"getRoundData(uint80)": get_round})
    document = {
        "chain_id": CHAIN_ID,
        "block": BLOCK,
        "rounds": {
            "status": "ok",
            "value": [
                {"round_id": str(r), "answer": str(a), "updated_at": u} for r, a, u in rounds
            ],
            "evidence": [
                {
                    "kind": "eth_call",
                    "address": feed,
                    "call": "getRoundData(uint80)",
                    "args": [str(rounds[0][0]), str(rounds[-1][0])],
                    "raw": None,
                    "error": None,
                }
            ],
        },
    }
    return chain, document


def test_each_round_of_a_feed_history_is_read_again():
    chain, document = _history([(1, 2_000, 10), (2, 2_010, 20), (3, 1_990, 30)])
    result = _run(document, Node(chain, CHAIN_ID))
    assert (result.matched, result.exit_code) == (3, 0)

    document["rounds"]["value"][1]["answer"] = "2011"
    result = _run(document, Node(chain, CHAIN_ID))
    assert [d.pointer for d in result.mismatched] == ["doc#/rounds/value/1"]
    assert "answer 2010" in result.mismatched[0].detail


def test_a_read_cited_twice_is_made_once():
    chain = Chain()
    chain.contract(TOKEN, decimals__=word(18))
    read = observed(EvmReader(chain, CHAIN_ID, BLOCK).call(TOKEN, "decimals()", ["uint8"]))
    document = {
        "chain_id": CHAIN_ID,
        "block": BLOCK,
        "a": read.model_dump(),
        "b": read.model_dump(),
    }
    node = Node(chain, CHAIN_ID)
    result = _run(document, node)
    assert (result.matched, node.requests) == (2, 1)


def test_evidence_outside_a_document_with_a_chain_and_block_is_counted_not_dropped():
    cite = {"kind": "eth_call", "address": TOKEN, "call": "decimals()", "args": [], "raw": "0x"}
    todo = plan({"doc": {"orphan": [cite]}})
    assert not todo.calls and todo.not_reexecuted == {"no chain, block or address": 1}
