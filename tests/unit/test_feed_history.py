"""The feed history reader: replayed recordings, and a hand-built feed for the edge cases."""

import json

import httpx
import pytest

from riskdesk.adapters.evm import EvmReader, decode, selector
from riskdesk.adapters.feed_history import MAX_ROUNDS, read_feed_history
from riskdesk.adapters.jsonrpc import (
    CallReverted,
    JsonRpc,
    RecordingRpc,
    ReplayRpc,
    RpcError,
)
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import FeedHistory, dumps
from tests.snapshots.record_feeds import DAY, FEEDS, HERE, path_for

pytestmark = pytest.mark.unit

FEED = "0x" + "fe" * 20
NOW = 1_800_000_000
PHASE = 7 << 64
RECORDED = [(c, f, d) for c, f, d, keep, _ in FEEDS if keep]


def word(n: int) -> str:
    return (n % (1 << 256)).to_bytes(32, "big").hex()


class FakeFeed:
    """A node serving one aggregator: ``rounds`` maps a round number to (answer, updatedAt)."""

    def __init__(self, rounds: dict[int, tuple[int, int]], phase: int = PHASE):
        self.rounds, self.phase, self.calls = rounds, phase, 0

    def call(self, method: str, params: list) -> object:
        self.calls += 1
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(NOW)}
        assert method == "eth_call", method
        data = params[0]["data"]
        if data[2:10] == selector("latestRoundData()").hex():
            number = max(self.rounds, default=0)
        elif data[2:10] == selector("getRoundData(uint80)").hex():
            number = int(data[10:], 16) - self.phase
        else:
            raise CallReverted("eth_call: execution reverted")
        if number not in self.rounds:
            raise CallReverted("eth_call: execution reverted: No data present")
        answer, updated = self.rounds[number]
        round_id = self.phase + number
        return "0x" + "".join(word(v) for v in (round_id, answer, updated, updated, round_id))


def history(rounds: dict[int, tuple[int, int]], days: int = 30) -> tuple[FeedHistory, FakeFeed]:
    chain = FakeFeed(rounds)
    return read_feed_history(EvmReader(chain, 1, 100), FEED, days * DAY), chain


def hourly(count: int) -> dict[int, tuple[int, int]]:
    """``count`` rounds one hour apart, the newest one hour before the block."""
    return {n: (2_000 + n, NOW - (count - n + 1) * 3_600) for n in range(1, count + 1)}


@pytest.mark.parametrize("chain_id,feed,days", RECORDED, ids=[f[1][:10] for f in RECORDED])
def test_replay_reproduces_the_recorded_history_byte_for_byte(chain_id, feed, days):
    base = path_for(chain_id, feed)
    meta = json.loads(base.with_suffix(".rpc.json").read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    expected = base.with_suffix(".history.json").read_text()
    assert dumps(read_feed_history(evm, feed, days * DAY)) == expected


def test_every_listed_feed_is_recorded_and_valid_against_the_schema():
    assert {path_for(c, f).with_suffix(".history.json") for c, f, *_ in FEEDS} == set(
        HERE.glob("*/*.history.json")
    )
    for path in HERE.glob("*/*.history.json"):
        text = path.read_text()
        assert dumps(FeedHistory.model_validate_json(text)) == text


def test_only_the_rounds_inside_the_window_are_kept_oldest_first():
    document, chain = history(hourly(1_000), days=2)
    rounds = document.rounds.value
    assert len(rounds) == 48 and document.complete and document.missing_rounds == 0
    assert rounds[0].updated_at == NOW - 48 * 3_600  # the window's first second is inside
    assert [r.updated_at for r in rounds] == sorted(r.updated_at for r in rounds)
    assert rounds[-1].round_id == str(PHASE + 1_000)
    assert document.block_timestamp == NOW
    # Bisection, not a walk from round 1: far fewer requests than the feed has rounds.
    assert chain.calls < 48 + 20


def test_a_phase_younger_than_the_window_is_read_whole_and_marked_incomplete():
    document, _ = history(hourly(10))
    assert len(document.rounds.value) == 10
    assert not document.complete
    assert "current phase starts inside the window" in document.rounds.reason


def test_a_feed_busier_than_the_cap_is_cut_to_its_newest_rounds():
    busy = {n: (1, NOW - (MAX_ROUNDS + 500 - n) * 60) for n in range(1, MAX_ROUNDS + 501)}
    document, _ = history(busy)
    assert len(document.rounds.value) == MAX_ROUNDS
    assert not document.complete and "cut to the newest" in document.rounds.reason


def test_an_unreadable_round_is_counted_not_invented():
    rounds = hourly(100)
    del rounds[97]
    document, _ = history(rounds, days=1)
    assert document.missing_rounds == 1
    assert len(document.rounds.value) == 23


@pytest.mark.parametrize(
    "rounds,why",
    [
        ({1: (5, NOW - 60)}, "feed's first"),
        ({1: (5, NOW - 60), 3: (5, NOW - 30)}, "serves no history"),
        ({n: (5, NOW - 60) for n in range(1, 6)}, "serves no history"),
    ],
    ids=["one round", "previous round missing", "same timestamp for every round"],
)
def test_a_feed_without_round_history_is_unknown_with_its_latest_round_kept(rounds, why):
    document, _ = history(rounds)
    assert document.rounds.status == "unknown" and why in document.rounds.reason
    assert document.rounds.evidence
    assert document.latest_round.value.updated_at == NOW - (60 if len(rounds) != 2 else 30)


def test_a_feed_that_does_not_answer_is_unknown_everywhere():
    document = read_feed_history(EvmReader(FakeFeed({}, phase=0), 1, 100), FEED)
    assert document.latest_round.status == document.rounds.status == "unknown"


def _transport(handler):
    return JsonRpc("http://node", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_a_batch_keeps_each_answer_with_its_request_and_a_revert_is_an_answer():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        answers = [
            (
                {"id": item["id"], "error": {"code": 3, "message": "execution reverted"}}
                if item["params"][0]["to"] == "0xbad"
                else {"id": item["id"], "result": "0x" + word(item["params"][0]["n"])}
            )
            for item in body
        ]
        return httpx.Response(200, json=list(reversed(answers)))  # order is not promised

    rpc = RecordingRpc(_transport(handler))
    calls = [("eth_call", [{"to": to, "n": n}, "0x1"]) for n, to in enumerate(["0xa", "0xbad"])]
    first, second = rpc.batch(calls)
    assert decode(["uint256"], bytes.fromhex(str(first)[2:])) == [0]
    assert isinstance(second, CallReverted)
    replayed = ReplayRpc(rpc.entries).batch(calls)
    assert replayed[0] == first and isinstance(replayed[1], CallReverted)


def test_a_rate_limited_batch_is_retried_after_a_wait_then_fails_loudly():
    waits: list[float] = []
    statuses = iter([429, 429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return httpx.Response(status, json=[{"id": 1, "result": "0x01"}] if status == 200 else {})

    rpc = JsonRpc(
        "http://node",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=waits.append,
    )
    assert rpc.batch([("eth_chainId", [])]) == ["0x01"]
    assert waits == [1.0, 3.0]
    always = JsonRpc(
        "http://node",
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429))),
        sleep=waits.append,
    )
    with pytest.raises(RpcError, match="429"):
        always.batch([("eth_chainId", [])])
