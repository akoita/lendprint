"""Approved reports are checked against the chain again; the site says what the check found."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.app import cli
from riskdesk.report import MarketReport, approve
from riskdesk.schema.market_config import dumps
from riskdesk.site import build_site
from riskdesk.verification import record_for, sentence, verify_reports
from tests.unit.test_verify import Node

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MARKET = "0x64d65c9a2d91c36d56fbc42d69e979335320169b3df63bf92789e2c8883fcc64"
BLOCK = 26675140
PUBLISHED = REPO / "reports" / "1" / MARKET / f"{BLOCK}.json"
RECORDED = REPO / "tests/snapshots/collect"
NOW = datetime(2026, 12, 28, 7, 0, tzinfo=UTC)


def _requests() -> list[dict[str, object]]:
    """Every read of the cbBTC / USDC report, recorded from an archive node."""
    return [
        entry
        for name in ("cbbtc-usdc.rpc.json", "cbbtc-usdc.verify-extra.rpc.json")
        for entry in json.loads((RECORDED / f"1-{BLOCK}-{name}").read_text())["requests"]
    ]


def _node(requests: list[dict[str, object]]):
    node = Node(ReplayRpc(requests), 1)
    return lambda chain_id: node


def _reports(tmp_path: Path, report: MarketReport | None = None) -> Path:
    reports = tmp_path / "reports"
    target = reports / "1" / MARKET
    target.mkdir(parents=True)
    text = dumps(report) if report else PUBLISHED.read_text()
    (target / f"{BLOCK}.json").write_text(text)
    return reports


def _page(tmp_path: Path, reports: Path, records: Path | None) -> str:
    build_site(reports, tmp_path / "site", NOW, verification=records)
    return (tmp_path / "site" / f"markets/1-{MARKET}/index.html").read_text()


def test_a_report_whose_reads_all_match_is_shown_as_checked(tmp_path, monkeypatch, capsys):
    reports, out = _reports(tmp_path), tmp_path / "records"
    node = _node(_requests())
    monkeypatch.setattr(
        cli, "cmd_verify_reports", lambda args, settings: cli.verify_stored_reports(args, node)
    )
    argv = ["verify-reports", str(reports), "--out", str(out), "--at", NOW.isoformat()]

    assert cli.main(argv) == 0

    record = json.loads((out / "1" / MARKET / f"{BLOCK}.json").read_text())
    assert record["result"] == "verified"
    assert record["reads"] == {"matched": 750, "different": 0, "failed": 0}
    assert "verified" in capsys.readouterr().err
    page = _page(tmp_path, reports, out)
    assert "Checked on 2026-12-28: all 750 reads gave the recorded answer" in page
    index = json.loads((tmp_path / "site/api/v1/index.json").read_text())
    assert index["markets"][0]["verification"]["result"] == "verified"


def test_a_read_that_no_longer_matches_is_shown_as_different_not_hidden(tmp_path):
    requests = _requests()
    changed = next(e for e in requests if e["method"] == "eth_call" and "result" in e)
    changed["result"] = "0x" + "f" * (len(str(changed["result"])) - 2)
    reports, out = _reports(tmp_path), tmp_path / "records"

    (record,) = verify_reports(reports, out, _node(requests), NOW)

    assert record["result"] == "different" and record["reads"]["different"] >= 1
    assert record["details"] and "/documents/" in record["details"][0]
    page = _page(tmp_path, reports, out)
    assert "reads or values differ from the report" in page
    assert "gave the recorded answer" not in page


def test_a_node_that_cannot_be_reached_is_not_verified_never_verified(tmp_path):
    reports, out = _reports(tmp_path), tmp_path / "records"

    (record,) = verify_reports(reports, out, lambda chain_id: None, NOW)

    assert record["result"] == "not_verified" and record["reads"]["matched"] == 0
    assert record["details"] == []  # a node's error text is not published
    page = _page(tmp_path, reports, out)
    assert "Not verified on 2026-12-28" in page and "so nothing is claimed" in page
    assert "gave the recorded answer" not in page


def test_a_record_of_other_content_does_not_count(tmp_path):
    reports, out = _reports(tmp_path), tmp_path / "records"
    verify_reports(reports, out, _node(_requests()), NOW)
    stored = MarketReport.model_validate_json(PUBLISHED.read_text())
    edited = stored.model_copy(update={"findings": stored.findings[1:], "status": "draft"})
    again = approve(edited.model_copy(update={"approval": None}), "Ada", NOW, None)

    assert record_for(out, stored) is not None
    assert record_for(out, again) is None
    assert sentence(None) == "Not checked against the chain since it was published"
    assert sentence(None) in _page(tmp_path, reports, None)
