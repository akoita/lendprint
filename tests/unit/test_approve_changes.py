"""Approving several reports: each one shows what changed since the last approved report."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.report import MarketReport, approve, why_not_publishable
from riskdesk.schema.market_config import dumps

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
#: The approved report on cbBTC / USDC.
STORED = next((REPO / "reports" / "1").glob("0x64d65c9a*/*.json"))
RULE = "control.single_key_freeze"


def _draft(block: int, without: str | None = None) -> MarketReport:
    report = json.loads(STORED.read_text())
    report.update(status="draft", approval=None, block=block)
    for document in report["documents"].values():
        if isinstance(document, dict) and "block" in document:
            document["block"] = block
    if without:
        report["findings"] = [f for f in report["findings"] if f["rule"] != without]
    return MarketReport.model_validate(report)


def _store(directory: Path, report: MarketReport) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{report.block}.json"
    path.write_text(dumps(report))
    return path


def test_a_new_finding_is_shown_as_appeared_and_each_report_gets_its_own_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = json.loads(STORED.read_text())["block"]
    at = datetime(2026, 12, 21, tzinfo=UTC)
    _store(tmp_path / "a", approve(_draft(base, without=RULE), "Ada", at, None))
    grown = _store(tmp_path / "a", _draft(base + 7200))
    _store(tmp_path / "b", approve(_draft(base), "Ada", at, None))
    same = _store(tmp_path / "b", _draft(base + 7200))

    assert main(["approve", str(grown), str(same), "--dry-run"]) == 0
    shown = capsys.readouterr().out.splitlines()
    assert json.loads(grown.read_text())["status"] == "draft"

    changes = [line for line in shown if line.startswith("  ")]
    assert changes and all("watch.finding_appeared" in line and RULE in line for line in changes)
    assert f"{len(changes)} changes since block {base}" in shown[0]
    assert shown[-1] == (
        f"{same}: cbBTC / USDC, block {base + 7200}: "
        f"no change since the approved report of block {base}"
    )

    assert main(["approve", str(grown), str(same), "--reviewer", "Ada"]) == 0
    for path in (grown, same):
        approved = MarketReport.model_validate_json(path.read_text())
        assert why_not_publishable(approved) is None
        assert approved.approval is not None and len(approved.approval.content_sha256) == 64


def test_a_first_report_says_there_is_nothing_to_compare_with_and_no_reviewer_approves_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _store(tmp_path, _draft(26_700_000))

    assert main(["approve", str(first)]) == 3

    printed = capsys.readouterr()
    assert "first report of this market" in printed.out
    assert "--reviewer is required" in printed.err
    assert json.loads(first.read_text())["status"] == "draft"
