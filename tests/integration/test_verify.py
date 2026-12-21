"""`riskdesk verify` against a real Anvil node: a document the reader wrote, then tampered."""

import json

import pytest

from riskdesk.app.cli import main

pytestmark = pytest.mark.integration

ANVIL_CHAIN = 31337


@pytest.fixture
def history(anvil_url, deploy_aggregator, tmp_path, capsys):
    """A feed history read from a deployed aggregator, as the CLI writes it."""
    feed = deploy_aggregator(8, 2_000_12345678)
    out = tmp_path / "histories"
    read = ["feed-history", feed, "--chain-id", str(ANVIL_CHAIN), "--rpc", anvil_url]
    assert main([*read, "--out", str(out)]) == 0
    capsys.readouterr()
    return out / str(ANVIL_CHAIN) / f"feed-{feed.lower()}.json"


def _verify(path, url, capsys) -> tuple[int, dict, str]:
    code = main(["verify", str(path), "--rpc", url])
    printed = capsys.readouterr()
    return code, json.loads(printed.out), printed.err


def test_a_document_the_reader_wrote_verifies(history, anvil_url, capsys):
    code, summary, _ = _verify(history, anvil_url, capsys)
    assert code == 0
    assert summary["calls"]["matched"] >= 3 and summary["calls"]["mismatched"] == 0
    assert summary["values"]["inconsistent"] == 0


def test_a_tampered_raw_answer_is_caught_and_listed(history, anvil_url, capsys):
    document = json.loads(history.read_text())
    cite = document["latest_round"]["evidence"][0]
    cite["raw"] = cite["raw"][:-1] + ("0" if cite["raw"][-1] != "0" else "1")
    history.write_text(json.dumps(document))

    code, summary, err = _verify(history, anvil_url, capsys)
    assert code == 1
    assert [row["call"] for row in summary["mismatches"]] == ["latestRoundData()"]
    assert summary["mismatches"][0]["pointer"].endswith("#/latest_round/evidence/0")
    assert "mismatch:" in err and "latestRoundData()" in err


def test_a_tampered_value_is_caught_and_listed(history, anvil_url, capsys):
    document = json.loads(history.read_text())
    document["latest_round"]["value"]["answer"] = "200099999999"
    history.write_text(json.dumps(document))

    code, summary, err = _verify(history, anvil_url, capsys)
    assert code == 1
    assert [row["pointer"] for row in summary["inconsistent_values"]] == [
        f"{history}#/latest_round/value"
    ]
    assert "inconsistent value:" in err


def test_a_node_that_does_not_answer_is_exit_3(history, capsys):
    code, summary, err = _verify(history, "http://127.0.0.1:1", capsys)
    assert code == 3
    assert summary["calls"]["matched"] == 0 and summary["calls"]["failed"] > 0
    assert "failed:" in err


def test_calls_lists_each_read_without_a_node(history, capsys):
    assert main(["verify", str(history), "--calls"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert {row["chain_id"] for row in rows} == {ANVIL_CHAIN}
    latest = next(row for row in rows if row["call"] == "latestRoundData()")
    assert latest["method"] == "eth_call" and latest["calldata"] == "0xfeaf968c"
    assert latest["block"] == json.loads(history.read_text())["block"]
