import json
import socket

import pytest

from riskdesk.app.cli import main

pytestmark = pytest.mark.unit


def test_health_command(capsys):
    code = main(
        ["health", "--collateral", "10", "--debt", "8600", "--price", "2000", "--lltv", "0.86"]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {
        "health_factor": "2",
        "liquidation_price": "1000",
        "price_drop_to_liquidation": "0.5",
    }


def test_feed_command_needs_an_rpc_url(capsys, monkeypatch):
    monkeypatch.delenv("RISKDESK_RPC_URL", raising=False)
    assert main(["feed", "0xfeed"]) == 2
    assert "RISKDESK_RPC_URL" in capsys.readouterr().err


def test_findings_on_an_empty_store(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("RISKDESK_DB", str(tmp_path / "f.sqlite3"))
    assert main(["findings"]) == 0
    assert capsys.readouterr().out == ""


def test_feed_command_reports_an_unreachable_node(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("RISKDESK_DB", str(tmp_path / "f.sqlite3"))
    with socket.socket() as s:  # a port that was free a moment ago: nothing listens on it
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert main(["feed", "0xfeed", "--rpc", f"http://127.0.0.1:{port}"]) == 3
    assert capsys.readouterr().err.startswith("error: cannot read feed 0xfeed:")


def test_schema_command_prints_the_committed_schema(capsys):
    from pathlib import Path

    assert main(["schema"]) == 0
    committed = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "riskdesk"
        / "schema"
        / "market-config.schema.json"
    )
    assert capsys.readouterr().out == committed.read_text()


def test_market_command_needs_an_rpc_url(capsys, monkeypatch):
    monkeypatch.delenv("RISKDESK_RPC_URL", raising=False)
    monkeypatch.delenv("RISKDESK_RPC_URL_1", raising=False)
    assert main(["market", "0x" + "ab" * 32, "--chain-id", "1"]) == 2
    assert "RISKDESK_RPC_URL_1" in capsys.readouterr().err


def test_reading_commands_pace_themselves_when_asked(monkeypatch):
    import argparse

    from riskdesk.app.cli import _chain_rpc
    from riskdesk.app.settings import Settings

    args = argparse.Namespace(rpc="http://127.0.0.1:1", chain_id=1)
    assert Settings.from_env({}).rpc_pace == 0
    assert _chain_rpc(args, Settings.from_env({}))._min_interval == 0
    paced = _chain_rpc(args, Settings.from_env({"RISKDESK_RPC_PACE": "0.4"}))
    assert paced._min_interval == 0.4 and len(paced._backoff) == 6
