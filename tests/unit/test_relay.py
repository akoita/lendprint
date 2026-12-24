"""The stress relay's answers to requests from newer Anvil forks, from a recording."""

from __future__ import annotations

import pytest

from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.stress.relay import SYSTEM_ACCOUNTS, Relay

pytestmark = pytest.mark.unit

HASH = "0x" + "ab" * 32
ACCOUNT = "0x" + "11" * 20
RECORDING = [
    {
        "method": "eth_getBlockByNumber",
        "params": ["0x10", False],
        "result": {"hash": HASH, "number": "0x10", "timestamp": "0x1"},
    },
    {"method": "eth_getBalance", "params": [ACCOUNT, "0x10"], "result": "0x5"},
]


def _ask(relay: Relay, method: str, params: list) -> dict:
    return relay.answer({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def test_a_block_named_by_hash_is_answered_as_by_number() -> None:
    relay = Relay(ReplayRpc(RECORDING))
    _ask(relay, "eth_getBlockByNumber", ["0x10", False])
    answer = _ask(relay, "eth_getBalance", [ACCOUNT, {"blockHash": HASH}])
    assert answer["result"] == "0x5"
    assert relay.lost() == {}


def test_a_hash_the_relay_never_saw_is_passed_on_unchanged() -> None:
    relay = Relay(ReplayRpc(RECORDING))
    answer = _ask(relay, "eth_getBalance", [ACCOUNT, {"blockHash": HASH}])
    assert "not in the recording" in answer["error"]["message"]
    assert relay.lost() == {"eth_getBalance": 1}


def test_a_system_account_the_recording_lacks_reads_empty_and_is_counted() -> None:
    relay = Relay(ReplayRpc(RECORDING))
    system = min(SYSTEM_ACCOUNTS)
    assert _ask(relay, "eth_getCode", [system, "0x10"])["result"] == "0x"
    assert _ask(relay, "eth_getTransactionCount", [system, "0x10"])["result"] == "0x0"
    assert relay.system_defaults == 2
    assert relay.lost() == {}


def test_any_other_missing_account_is_still_lost() -> None:
    relay = Relay(ReplayRpc(RECORDING))
    answer = _ask(relay, "eth_getCode", ["0x" + "22" * 20, "0x10"])
    assert "error" in answer
    assert relay.lost() == {"eth_getCode": 1}


@pytest.mark.parametrize("method", ["anvil_nodeInfo", "eth_getBlockAccessList"])
def test_requests_newer_anvil_does_without_are_refused_but_not_lost(method: str) -> None:
    relay = Relay(ReplayRpc(RECORDING))
    assert "error" in _ask(relay, method, [])
    assert relay.lost() == {}
