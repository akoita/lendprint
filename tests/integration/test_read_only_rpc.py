"""A risk desk client cannot broadcast: proved against a node that would accept it.

Anvil unlocks its accounts, so ``eth_sendTransaction`` from one of them succeeds for any
client that sends it. The client the risk desk builds for a network never sends it.
"""

import pytest

from riskdesk.adapters.jsonrpc import JsonRpc, WriteRefused
from tests.common.waiting import wait_until

pytestmark = pytest.mark.integration

SENDER = "0xa0Ee7A142d267C1f36714E4a8F75612F20a79720"  # Anvil's tenth account, public
TRANSFER = {"from": SENDER, "to": "0x000000000000000000000000000000000000dEaD", "value": "0x1"}


def _nonce(rpc: JsonRpc) -> int:
    return int(str(rpc.call("eth_getTransactionCount", [SENDER, "latest"])), 16)


def test_a_reading_client_cannot_send_a_transaction_the_node_would_accept(anvil_url):
    reader = JsonRpc(anvil_url)
    before = _nonce(reader)

    with pytest.raises(WriteRefused):
        reader.call("eth_sendTransaction", [TRANSFER])
    with pytest.raises(WriteRefused):
        reader.batch([("eth_sendTransaction", [TRANSFER])])
    with pytest.raises(WriteRefused):
        reader.call("eth_sendRawTransaction", ["0x02f8"])
    assert _nonce(reader) == before

    # The same request through the one client that may write: the node takes it. So the
    # refusal above is the client's, not the node's.
    fork = JsonRpc(anvil_url, local_fork=True)
    fork.call("eth_sendTransaction", [TRANSFER])
    # Anvil answers with the hash and mines just after, so the count is read once mined.
    wait_until(
        lambda: _nonce(reader) == before + 1,
        timeout=10,
        interval=0.1,
        description="the transfer to be mined",
    )
