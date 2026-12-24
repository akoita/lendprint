"""The MCP server reads the chain now when it has an RPC URL, and says when it cannot.

The chain is a recording of every request one collection of cbBTC / USDC made at block
26,675,140, answered offline. "Latest" is that block: the replay answers
``eth_blockNumber`` with it, as a node would have then.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.adapters.jsonrpc import ReplayRpc, RpcError
from riskdesk.app import cli
from riskdesk.live import LiveSource
from riskdesk.mcp_server import Catalogue, Desk, Server

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MARKET = "0x64d65c9a2d91c36d56fbc42d69e979335320169b3df63bf92789e2c8883fcc64"
BLOCK = 26675140
RECORDING = REPO / "tests/snapshots/collect/1-26675140-cbbtc-usdc.rpc.json"
VAULT_RECORDING = REPO / "tests/snapshots/morpho/1/vault-0xbeef01735c132ada.rpc.json"
NOW = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)


class AtBlock:
    """A replayed node whose latest block is ``block``."""

    def __init__(self, recording: Path, block: int) -> None:
        self.replay = ReplayRpc.load(recording)
        self.block = block
        self.requests = 0

    def call(self, method: str, params: list) -> object:
        self.requests += 1
        if method == "eth_blockNumber":
            return hex(self.block)
        return self.replay.call(method, params)

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        self.requests += len(calls)
        return self.replay.batch(calls)


@pytest.fixture(scope="module")
def catalogue() -> Catalogue:
    loaded, _ = Catalogue.load(REPO / "reports")
    return loaded


def _server(catalogue: Catalogue, rpc: object | None) -> Server:
    live = LiveSource(lambda chain_id: rpc if chain_id == 1 else None)
    return Server(Desk(catalogue, live, now=lambda: NOW))


def _call(server: Server, name: str, **arguments: object) -> dict:
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert response is not None
    return response["result"]


def _ok(server: Server, name: str, **arguments: object) -> dict:
    result = _call(server, name, **arguments)
    assert result["isError"] is False, result
    return result["structuredContent"]


def test_read_market_reads_the_latest_block_and_says_how_to_read_it_again(
    catalogue, tmp_path, monkeypatch, capsys
):
    answer = _ok(
        _server(catalogue, AtBlock(RECORDING, BLOCK)), "read_market", chain_id=1, market_id=MARKET
    )["result"]

    assert (answer["source"], answer["block"]) == ("live", BLOCK)
    assert answer["market"]["market_id"] == MARKET
    assert answer["rerun"]["command"] == f"riskdesk market {MARKET} --chain-id 1 --block {BLOCK}"
    assert answer["rerun"]["chain_reads"] > 0

    # The command it names reads the same document, field for field.
    monkeypatch.setattr(cli, "_chain_rpc", lambda args, settings: ReplayRpc.load(RECORDING))
    argv = answer["rerun"]["command"].split()[1:]
    assert cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out) == answer["market"]


def test_read_market_marks_the_token_symbols_it_read_as_untrusted(catalogue):
    structured = _ok(
        _server(catalogue, AtBlock(RECORDING, BLOCK)), "read_market", chain_id=1, market_id=MARKET
    )
    pointers = structured["untrusted"]["pointers"]

    assert "/result/market/collateral_token/symbol/value" in pointers


def test_without_an_rpc_url_read_market_serves_the_stored_report_and_its_date(catalogue):
    answer = _ok(_server(catalogue, None), "read_market", chain_id=1, market_id=MARKET)["result"]
    newest = catalogue.get(1, MARKET, None)

    assert answer["source"] == "stored_report"
    assert answer["block"] == newest.report.block
    assert answer["generated_at"] == newest.data["generated_at"]
    assert str(newest.report.block) in answer["note"] and "not the current state" in answer["note"]
    assert answer["market"] == newest.data["documents"]["market"]


def test_without_an_rpc_url_a_block_cannot_be_asked_for(catalogue):
    result = _call(
        _server(catalogue, None), "read_market", chain_id=1, market_id=MARKET, block=BLOCK
    )

    assert result["isError"] is True
    assert "no RPC URL" in result["content"][0]["text"]


def test_read_vault_reads_live_and_refuses_without_an_rpc_url(catalogue):
    meta = json.loads(VAULT_RECORDING.read_text())
    live = _server(catalogue, AtBlock(VAULT_RECORDING, meta["block"]))

    answer = _ok(live, "read_vault", chain_id=1, vault=meta["target"])["result"]
    assert (answer["source"], answer["block"]) == ("live", meta["block"])
    assert answer["rerun"]["command"].startswith(f"riskdesk vault {meta['target']} ")

    refused = _call(_server(catalogue, None), "read_vault", chain_id=1, vault=meta["target"])
    assert refused["isError"] is True
    assert "no stored vault report" in refused["content"][0]["text"]


def test_assess_market_runs_every_check_live_and_matches_the_approved_report_of_that_block(
    catalogue,
):
    answer = _ok(
        _server(catalogue, AtBlock(RECORDING, BLOCK)), "assess_market", chain_id=1, market_id=MARKET
    )["result"]
    approved = catalogue.get(1, MARKET, BLOCK)

    assert (answer["source"], answer["approved"], answer["block"]) == ("live", False, BLOCK)
    assert "draft" in answer["note"]
    assert answer["generated_at"] == NOW.isoformat().replace("+00:00", "Z")
    assert answer["severity"] == approved.report.severity
    assert [f["rule"] for f in answer["findings"]] == [f.rule for f in approved.report.findings]
    assert [f["index"] for f in answer["findings"]] == list(range(len(answer["findings"])))


def test_assess_market_without_an_rpc_url_is_the_newest_approved_report(catalogue):
    answer = _ok(_server(catalogue, None), "assess_market", chain_id=1, market_id=MARKET)["result"]
    newest = catalogue.get(1, MARKET, None)

    assert (answer["source"], answer["approved"]) == ("stored_report", True)
    assert answer["block"] == newest.report.block
    assert len(answer["findings"]) == len(newest.report.findings)


class Broken:
    def call(self, method: str, params: list) -> object:
        raise RpcError("connection refused")

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        raise RpcError("connection refused")


def test_a_failed_live_read_is_an_error_result_never_a_stored_answer(catalogue):
    result = _call(_server(catalogue, Broken()), "read_market", chain_id=1, market_id=MARKET)

    assert result["isError"] is True
    assert "the live read failed: connection refused" in result["content"][0]["text"]


def test_list_markets_says_which_chains_are_read_live(catalogue):
    markets = _ok(_server(catalogue, AtBlock(RECORDING, BLOCK)), "list_markets")["result"][
        "markets"
    ]

    assert markets and all(m["live"] is True for m in markets if m["chain_id"] == 1)


def test_the_command_says_whether_it_reads_live(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(""))
    monkeypatch.setenv("RISKDESK_RPC_URL_1", "http://127.0.0.1:9")

    assert cli.main(["mcp", str(REPO / "reports")]) == 0
    assert "live reads on chains 1" in capsys.readouterr().err

    assert cli.main(["mcp", str(REPO / "reports"), "--offline"]) == 0
    assert "no RPC URL: stored reports only" in capsys.readouterr().err
