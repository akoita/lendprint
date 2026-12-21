"""ChainlinkFeed and the `feed` command against a real Anvil node."""

import json
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from riskdesk.adapters.chainlink import ChainlinkFeed, JsonRpc, RpcError
from riskdesk.app.cli import main

pytestmark = pytest.mark.integration


def test_reads_answer_decimals_and_round(anvil_url, deploy_aggregator):
    feed = deploy_aggregator(8, 2_000_12345678)
    reading = ChainlinkFeed(JsonRpc(anvil_url)).latest(feed)
    assert reading.source == feed.lower()
    assert reading.answer == D("2000.12345678")
    assert reading.round_id == 2  # the constructor's set() moves round 1 to 2
    assert abs((datetime.now(UTC) - reading.updated_at).total_seconds()) < 120


def test_negative_answers_decode_as_negative(anvil_url, deploy_aggregator):
    feed = deploy_aggregator(8, -5)
    assert ChainlinkFeed(JsonRpc(anvil_url)).latest(feed).answer == D("-0.00000005")


def test_a_contract_that_is_not_a_feed_raises(anvil_url):
    # No code at this address: eth_call returns empty data, which is not 5 ABI words.
    with pytest.raises(RpcError):
        ChainlinkFeed(JsonRpc(anvil_url)).latest("0x000000000000000000000000000000000000dEaD")


def test_feed_command_records_and_sends_a_finding(
    anvil_url, deploy_aggregator, tmp_path, monkeypatch, capsys
):
    feed = deploy_aggregator(8, 0)  # a zero answer is a critical finding
    outbox = tmp_path / "outbox.jsonl"
    monkeypatch.setenv("RISKDESK_RPC_URL", anvil_url)
    monkeypatch.setenv("RISKDESK_DB", str(tmp_path / "f.sqlite3"))
    monkeypatch.setenv("RISKDESK_OUTBOX", str(outbox))

    assert main(["feed", feed]) == 1
    printed = json.loads(capsys.readouterr().out)
    assert [f["rule"] for f in printed["findings"]] == ["feed.non_positive"]

    sent = [json.loads(line) for line in outbox.read_text().splitlines()]
    assert [f["rule"] for f in sent] == ["feed.non_positive"]
    assert sent[0]["evidence"][0]["address"] == feed.lower()

    assert main(["findings"]) == 0
    stored = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [f["rule"] for f in stored] == ["feed.non_positive"]


def test_feed_command_on_a_healthy_feed_exits_zero(
    anvil_url, deploy_aggregator, tmp_path, monkeypatch, capsys
):
    feed = deploy_aggregator(8, 2_000_00000000)
    monkeypatch.setenv("RISKDESK_DB", str(tmp_path / "f.sqlite3"))
    monkeypatch.delenv("RISKDESK_OUTBOX", raising=False)
    assert main(["feed", feed, "--rpc", anvil_url]) == 0
    assert json.loads(capsys.readouterr().out)["findings"] == []
