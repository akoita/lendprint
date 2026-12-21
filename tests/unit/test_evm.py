import pytest

from riskdesk.adapters.evm import (
    EvmReader,
    argument_types,
    decode,
    encode_args,
    keccak256,
    selector,
)
from riskdesk.adapters.jsonrpc import CallReverted, RecordingRpc, ReplayRpc, RpcError

pytestmark = pytest.mark.unit


def word(n: int) -> str:
    return n.to_bytes(32, "big").hex()


def test_keccak_and_selectors_match_known_values():
    assert (
        keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    )
    assert selector("decimals()").hex() == "313ce567"
    assert selector("latestRoundData()").hex() == "feaf968c"


def test_encode_args():
    raw = encode_args(["address", "bytes32", "uint256"], ["0xAbC" + "0" * 37, "0x" + "11" * 32, 7])
    assert raw.hex() == word(int("abc" + "0" * 37, 16)) + "11" * 32 + word(7)
    with pytest.raises(ValueError):
        encode_args(["bytes32"], ["0x1234"])
    # bytes4 is left-aligned in its word, unlike an integer.
    assert encode_args(["bytes4"], ["0xfeaf968c"]).hex() == "feaf968c" + "00" * 28
    with pytest.raises(ValueError):
        encode_args(["bytes4"], ["0xfeaf"])


def test_a_tuple_of_static_arguments_is_encoded_as_its_members():
    quote = "quoteExactInputSingle((address,address,uint256,uint24,uint160))"
    assert selector(quote).hex() == "c6a5026a"  # Uniswap v3 QuoterV2
    assert argument_types(quote) == ["address", "address", "uint256", "uint24", "uint160"]
    assert argument_types("decimals()") == []
    assert argument_types("getPool(address,address,uint24)") == ["address", "address", "uint24"]

    class Echo:
        def call(self, method, params):
            return "0x" + params[0]["data"][10:]

    read = EvmReader(Echo(), 1, 1).call(
        "0x" + "01" * 20,
        "f((address,uint24),uint256)",
        ["address", "uint24", "uint256"],
        ["0xaa", 500, 7],
    )
    assert read.values == ("0x" + "00" * 19 + "aa", 500, 7)


def test_decode_static_and_string():
    address = "00" * 12 + "ab" * 20
    raw = bytes.fromhex(address + word(1) + word(2**128 - 1) + word(2**256 - 1))
    assert decode(["address", "bool", "uint128", "int256"], raw) == [
        "0x" + "ab" * 20,
        True,
        2**128 - 1,
        -1,
    ]
    text = bytes.fromhex(word(32) + word(4)) + b"USDC".ljust(32, b"\0")
    assert decode(["string"], text) == ["USDC"]


@pytest.mark.parametrize(
    ("types", "raw"),
    [
        (["address"], word(2**160)),  # dirty high bytes
        (["bool"], word(2)),
        (["uint8"], word(256)),
        (["uint256"], "00" * 31),  # short
        (["string"], word(33) + word(1)),  # misaligned offset
    ],
)
def test_decode_rejects_what_does_not_fit(types, raw):
    with pytest.raises(ValueError):
        decode(types, bytes.fromhex(raw))


def _reader(entries):
    return EvmReader(ReplayRpc(entries), chain_id=1, block=100)


def _eth_call(to, signature, result=None, revert=None, args=""):
    entry = {
        "method": "eth_call",
        "params": [{"to": to, "data": "0x" + selector(signature).hex() + args}, hex(100)],
    }
    entry.update({"revert": revert} if revert else {"result": result})
    return entry


def test_a_read_keeps_raw_bytes_and_a_revert_is_evidence_not_an_exception():
    token = "0x" + "aa" * 20
    reader = _reader(
        [
            _eth_call(token, "decimals()", "0x" + word(6)),
            _eth_call(token, "paused()", revert="execution reverted"),
            _eth_call(token, "owner()", "0x"),
        ]
    )
    ok = reader.call(token, "decimals()", ["uint8"])
    assert (ok.ok, ok.values, ok.raw) == (True, (6,), "0x" + word(6))
    reverted = reader.call(token, "paused()", ["bool"])
    assert not reverted.ok and reverted.error.startswith("reverted")
    empty = reader.call(token, "owner()", ["address"])
    assert not empty.ok and empty.error.startswith("empty result")
    assert reader.requests == 3


def test_replay_refuses_a_request_the_recording_does_not_hold():
    with pytest.raises(RpcError, match="not in the recording"):
        _reader([]).call("0x" + "aa" * 20, "decimals()", ["uint8"])


def test_recording_keeps_answers_and_reverts_and_replays_them(tmp_path):
    token = "0x" + "aa" * 20
    source = ReplayRpc(
        [
            _eth_call(token, "decimals()", "0x" + word(18)),
            _eth_call(token, "paused()", revert="execution reverted"),
        ]
    )
    recording = RecordingRpc(source)
    reader = EvmReader(recording, 1, 100)
    reader.call(token, "decimals()", ["uint8"])
    reader.call(token, "paused()", ["bool"])
    recording.save(tmp_path / "r.json", chain_id=1, block=100)
    replay = ReplayRpc.load(tmp_path / "r.json")
    with pytest.raises(CallReverted):
        replay.call(*[_eth_call(token, "paused()", revert="x")[k] for k in ("method", "params")])
    assert EvmReader(replay, 1, 100).call(token, "decimals()", ["uint8"]).values == (18,)


class LogNode:
    """Serves logs, code from a creation block, and one function only one sender may call."""

    def __init__(self, batched: bool):
        self.asked: list[tuple[int, int]] = []
        self.batches: list[int] = []
        if batched:
            self.batch = self._batch

    def call(self, method, params):
        if method == "eth_getCode":
            return "0x6080" if int(params[1], 16) >= 1_234 else "0x"
        if method == "eth_call":
            if params[0].get("from") != "0x" + "0a" * 20:
                raise CallReverted("eth_call: execution reverted")
            return "0x"
        low, high = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
        self.asked.append((low, high))
        return [{"blockNumber": hex(low)}]

    def _batch(self, calls):
        self.batches.append(len(calls))
        return [self.call(method, params) for method, params in calls]


@pytest.mark.parametrize("batched", [False, True])
def test_a_long_log_read_asks_one_span_at_a_time_and_keeps_the_order(batched):
    node = LogNode(batched)
    evm = EvmReader(node, 1, 30_000)
    logs = evm.logs_between("0x" + "01" * 20, [["0xaa"]], 5, 125_004)
    assert node.asked[0] == (5, 10_004) and node.asked[-1] == (120_005, 125_004)
    assert len(node.asked) == evm.requests == 13
    assert [int(log["blockNumber"], 16) for log in logs] == [low for low, _ in node.asked]
    assert node.batches == ([10, 3] if batched else [])


def test_the_first_block_with_code_is_found_by_bisection():
    evm = EvmReader(LogNode(False), 1, 30_000)
    assert evm.deployed_at("0x" + "01" * 20) == 1_234
    assert evm.requests <= 17
    assert EvmReader(LogNode(False), 1, 1_000).deployed_at("0x" + "01" * 20) is None


def test_a_simulated_call_names_its_sender_and_is_ok_only_without_a_revert():
    evm = EvmReader(LogNode(False), 1, 30_000)
    token, holder = "0x" + "01" * 20, "0x" + "0a" * 20
    done = evm.simulate(holder, token, "mint(address,uint256)", [holder, 1])
    assert done.ok and done.args[0] == f"from {holder}"
    refused = evm.simulate("0x" + "0b" * 20, token, "mint(address,uint256)", [holder, 1])
    assert not refused.ok and "reverted" in refused.error
