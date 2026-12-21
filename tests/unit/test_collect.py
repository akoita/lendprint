"""One command reads a whole market: the same documents as the published report, or nothing."""

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.adapters.chainlink import RpcError
from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.app import cli
from riskdesk.app.collect import collect, published_markets, refresh

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MARKET = "0x64d65c9a2d91c36d56fbc42d69e979335320169b3df63bf92789e2c8883fcc64"
BLOCK = 26675140
#: Every request of one collection of cbBTC / USDC, recorded from an archive node.
RECORDING = REPO / "tests/snapshots/collect/1-26675140-cbbtc-usdc.rpc.json"
#: The approved report of the same market at the same block, built from separate reads.
PUBLISHED = REPO / "reports" / "1" / MARKET / f"{BLOCK}.json"


def _entries() -> list[dict[str, object]]:
    return json.loads(RECORDING.read_text())["requests"]


def _args(tmp_path: Path, *extra: str) -> list[str]:
    return ["collect", MARKET, "--chain-id", "1", "--block", str(BLOCK), *extra]


def _run(monkeypatch: pytest.MonkeyPatch, rpc: ReplayRpc, argv: list[str]) -> int:
    monkeypatch.setattr(cli, "_chain_rpc", lambda args, settings: rpc)
    return cli.main(argv)


def test_one_collection_writes_the_six_documents_of_the_market(tmp_path: Path) -> None:
    done = collect(ReplayRpc(_entries()), 1, MARKET.upper().replace("0X", "0x"), tmp_path, BLOCK)

    token = "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(done.files)
    assert done.files == [
        f"market-{MARKET}.json",
        "feed-0xf4030086522a5beea4988f8ca5b36dbc97bee88c.json",
        f"token-{token}.json",
        f"backing-{token}.json",
        f"supply-{token}.json",
        f"quote-{MARKET}.json",
    ]
    assert (done.block, done.market_id, done.requests) == (BLOCK, MARKET, 853)


def test_the_draft_equals_the_published_report_of_the_same_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "drafts" / "{block}.json"
    argv = _args(tmp_path, "--out", str(tmp_path / "docs"), "--report", str(target))

    code = _run(monkeypatch, ReplayRpc(_entries()), [*argv, "--generated-at", "2026-12-21"])

    assert code == 0
    draft = json.loads((tmp_path / "drafts" / f"{BLOCK}.json").read_text())
    published = json.loads(PUBLISHED.read_text())
    assert draft["status"] == "draft" and draft["approval"] is None
    for part in ("documents", "findings", "unevaluated", "severity", "checks"):
        assert draft[part] == published[part], part
    assert f"draft report {tmp_path / 'drafts' / f'{BLOCK}.json'}" in capsys.readouterr().err


def test_a_read_that_fails_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The last document read is the quote: without its requests, no earlier file may stay."""
    entries = _entries()
    out, target = tmp_path / "docs", tmp_path / "draft.json"
    with pytest.raises(RpcError, match="not in the recording"):
        collect(ReplayRpc(entries[:-1]), 1, MARKET, out, BLOCK)
    assert not out.exists()

    argv = _args(tmp_path, "--out", str(out), "--report", str(target))
    code = _run(monkeypatch, ReplayRpc(entries[:-1]), argv)

    assert code == 3
    assert not out.exists() and not target.exists()
    assert "nothing was written" in capsys.readouterr().err


def test_without_an_rpc_url_the_command_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("RISKDESK_RPC_URL", "RISKDESK_RPC_URL_1"):
        monkeypatch.delenv(name, raising=False)

    assert cli.main(_args(tmp_path, "--out", str(tmp_path / "docs"))) == 2
    assert "RISKDESK_RPC_URL_1" in capsys.readouterr().err


def _stored(tmp_path: Path) -> Path:
    """A reports directory holding one older approved report of the market."""
    reports = tmp_path / "reports"
    (reports / "1" / MARKET).mkdir(parents=True)
    shutil.copy(PUBLISHED, reports / "1" / MARKET / "26000000.json")
    return reports


def test_refresh_writes_a_draft_beside_the_stored_report_and_never_replaces_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = _stored(tmp_path)
    assert published_markets(reports) == [(1, MARKET)]
    argv = ["refresh", str(reports), "--documents", str(tmp_path / "docs"), "--block", str(BLOCK)]

    assert _run(monkeypatch, ReplayRpc(_entries()), argv) == 0

    draft = reports / "1" / MARKET / f"{BLOCK}.json"
    written = json.loads(draft.read_text())
    assert written["status"] == "draft"
    assert written["documents"] == json.loads(PUBLISHED.read_text())["documents"]
    assert "1 drafts written, 0 already stored, 0 markets not read" in capsys.readouterr().err

    draft.write_text(PUBLISHED.read_text())  # the approved report of that block
    assert _run(monkeypatch, ReplayRpc(_entries()), argv) == 0
    assert json.loads(draft.read_text())["status"] == "approved"
    assert "0 drafts written, 1 already stored" in capsys.readouterr().err


def test_refresh_names_a_market_it_could_not_read_and_writes_no_draft_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = _stored(tmp_path)
    done = refresh(
        lambda chain: ReplayRpc(_entries()[:-1]),
        reports,
        tmp_path / "docs",
        datetime(2026, 12, 28, tzinfo=UTC),
        BLOCK,
    )
    assert list(done.failures) == [f"1/{MARKET}"] and not done.drafts

    argv = ["refresh", str(reports), "--documents", str(tmp_path / "docs"), "--block", str(BLOCK)]
    assert _run(monkeypatch, ReplayRpc(_entries()[:-1]), argv) == 3
    assert [p.name for p in (reports / "1" / MARKET).iterdir()] == ["26000000.json"]
    assert f"FAILED  1/{MARKET}" in capsys.readouterr().err
