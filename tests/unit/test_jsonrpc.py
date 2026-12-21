"""The JSON-RPC client against a metered endpoint: waits, paces, and keeps the key private."""

from __future__ import annotations

import httpx
import pytest

from riskdesk.adapters.jsonrpc import (
    READ_ONLY_METHODS,
    JsonRpc,
    RpcError,
    WriteRefused,
    endpoint_name,
)
from riskdesk.stress.relay import ABSENT_METHODS, OPTIONAL_METHODS
from riskdesk.stress.relay import READ_METHODS as RELAY_READS

URL = "https://node.example/v3/0123456789abcdef?apikey=s3cret"


def _rpc(handler, **kwargs) -> JsonRpc:
    return JsonRpc(URL, client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs)


def test_an_endpoint_is_named_by_scheme_and_host_only():
    assert endpoint_name(URL) == "https://node.example"


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(429),
        lambda request: httpx.Response(500, text="boom"),
        lambda request: httpx.Response(200, text="not json"),
    ],
)
def test_no_error_message_holds_the_key_in_the_url(handler):
    rpc = _rpc(handler, sleep=lambda seconds: None)
    for send in (lambda: rpc.call("eth_chainId", []), lambda: rpc.batch([("eth_chainId", [])])):
        with pytest.raises(RpcError) as raised:
            send()
        message = str(raised.value)
        assert "node.example" in message
        assert "0123456789abcdef" not in message and "s3cret" not in message
        assert raised.value.__cause__ is None  # the transport error would print the URL


def test_a_connection_failure_does_not_print_the_url_either():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(RpcError) as raised:
        _rpc(refuse).call("eth_chainId", [])
    assert str(raised.value) == "eth_chainId: ConnectError from https://node.example"


def test_a_rate_limited_single_call_is_retried_after_a_wait():
    waits: list[float] = []
    statuses = iter([429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return httpx.Response(status, json={"id": 1, "result": "0x01"} if status == 200 else {})

    assert _rpc(handler, sleep=waits.append).call("eth_chainId", []) == "0x01"
    assert waits == [1.0]


def test_requests_are_spaced_by_the_minimum_interval():
    now = [100.0]
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(round(seconds, 3))
        now[0] += seconds

    rpc = _rpc(
        lambda request: httpx.Response(200, json={"id": 1, "result": "0x01"}),
        sleep=sleep,
        min_interval=0.5,
        clock=lambda: now[0],
    )
    rpc.call("eth_chainId", [])  # the first request does not wait
    now[0] += 0.2
    rpc.call("eth_chainId", [])  # 0.2 s later: waits the other 0.3 s
    now[0] += 2.0
    rpc.call("eth_chainId", [])  # long after: no wait
    assert waits == [0.3]


# --------------------------------------------------------------------------- read-only

WRITES = [
    "eth_sendRawTransaction",
    "eth_sendTransaction",
    "eth_sign",
    "eth_signTransaction",
    "personal_sendTransaction",
    "anvil_setBalance",
    "evm_mine",
    "eth_newMethodNobodyListed",
]


def _counting():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x1"})

    return seen, handler


@pytest.mark.parametrize("method", WRITES)
def test_a_method_that_is_not_a_listed_read_is_refused_before_anything_is_sent(method):
    seen, handler = _counting()
    rpc = _rpc(handler)

    with pytest.raises(WriteRefused, match="nothing was sent to https://node.example"):
        rpc.call(method, ["0xdeadbeef"])
    with pytest.raises(WriteRefused):
        rpc.batch([("eth_chainId", []), (method, ["0xdeadbeef"]), ("eth_blockNumber", [])])

    assert seen == []


def test_every_listed_method_reads():
    assert not [
        m
        for m in READ_ONLY_METHODS
        if any(word in m.lower() for word in ("send", "sign", "submit", "set", "mine", "new"))
    ]
    seen, handler = _counting()
    rpc = _rpc(handler)
    for method in sorted(READ_ONLY_METHODS):
        rpc.call(method, [])
    assert len(seen) == len(READ_ONLY_METHODS)


def test_the_relay_forwards_nothing_the_client_would_refuse():
    assert RELAY_READS | ABSENT_METHODS | OPTIONAL_METHODS <= READ_ONLY_METHODS


@pytest.mark.parametrize(
    "url",
    [URL, "http://127.0.0.1.example:8545", "http://10.0.0.5:8545", "http://anvil:8545"],
)
def test_only_an_endpoint_on_this_machine_can_be_a_local_fork(url):
    with pytest.raises(ValueError, match="only a local fork takes writes"):
        JsonRpc(url, local_fork=True)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_a_local_fork_takes_every_method(host):
    seen, handler = _counting()
    rpc = JsonRpc(
        f"http://{host}:8545",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        local_fork=True,
    )

    assert rpc.call("eth_sendTransaction", [{}]) == "0x1"
    assert len(seen) == 1
