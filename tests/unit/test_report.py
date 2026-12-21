"""The market report: built from stored documents, self-contained, and a draft until approved."""

import json
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest

from riskdesk.app.cli import main
from riskdesk.checks.report import SEVERITIES
from riskdesk.report import (
    DISCLAIMER,
    QUESTION_OF,
    MarketReport,
    approve,
    build,
    content_sha256,
    json_schema,
    resolve,
    why_not_publishable,
)
from riskdesk.schema.market_config import dumps
from riskdesk.verify import plan

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
BACKTEST = REPO / "tests" / "snapshots" / "backtest"
HEALTHY = BACKTEST / "1-24852769"
#: An incident case with every document: sdeUSD / USDC, eight days before it lost its peg.
INCIDENT, INCIDENT_MARKET = BACKTEST / "1-23665071", None
NOW = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)
MARKETS = sorted(
    (path.parent, path.stem.removeprefix("market-")) for path in BACKTEST.glob("1-*/market-*.json")
)


def _incident() -> MarketReport:
    market = next(INCIDENT.glob("market-*.json")).stem.removeprefix("market-")
    return build(INCIDENT, market, NOW)


def test_there_are_stored_markets_to_build_from():
    assert len(MARKETS) >= 50


@pytest.mark.parametrize(("directory", "market"), MARKETS, ids=lambda v: str(v)[-12:])
def test_every_evidence_pointer_resolves_inside_the_report(directory, market):
    report = build(directory, market, NOW)
    document = json.loads(dumps(report))
    cited = [p for item in document["findings"] + document["unevaluated"] for p in item["evidence"]]
    for pointer in cited:
        resolve(document, pointer)  # raises LookupError when nothing is there
    assert all(pointer.startswith("/documents/") for pointer in cited)


def test_a_report_states_its_block_rule_set_and_disclaimer():
    report = _incident()
    assert (report.chain_id, report.block) == (1, 23665071)
    assert report.status == "draft" and report.approval is None
    assert report.disclaimer == DISCLAIMER and "not financial" in DISCLAIMER
    assert set(report.check_versions) == {
        "oracle",
        "liveness",
        "control",
        "backing",
        "supply",
        "exit",
    }
    assert report.generated_at == NOW


def test_findings_are_sorted_by_severity_and_grouped_by_question():
    report = _incident()
    ranks = [SEVERITIES.index(f.severity) for f in report.findings]
    assert ranks == sorted(ranks, reverse=True) and ranks
    assert report.severity == report.findings[0].severity == "high"
    assert {f.question for f in report.findings} <= {"price", "control", "exit"}
    assert all(QUESTION_OF[f.check] == f.question for f in report.findings)
    high = next(f for f in report.findings if f.rule == "exit.sale_below_borrow_limit")
    assert high.question == "exit" and high.evidence


def test_a_report_with_no_finding_has_severity_none(tmp_path):
    report = _incident()
    quiet = report.model_copy(update={"findings": [], "severity": "none"})
    assert MarketReport.model_validate_json(dumps(quiet)).severity == "none"


def test_a_missing_document_leaves_rules_unevaluated_not_the_report_unbuilt(tmp_path):
    source = next(INCIDENT.glob("market-*.json"))
    (tmp_path / source.name).write_text(source.read_text())
    report = build(tmp_path, source.stem.removeprefix("market-"), NOW)
    assert report.documents.control is None and report.documents.quote is None
    assert {u.check for u in report.unevaluated} >= {"collateral_control", "collateral_backing"}
    with pytest.raises(FileNotFoundError):
        build(tmp_path, "0x" + "00" * 32, NOW)


def test_a_stress_result_of_another_market_is_refused(tmp_path):
    source = next(INCIDENT.glob("market-*.json"))
    market = source.stem.removeprefix("market-")
    (tmp_path / source.name).write_text(source.read_text())
    stored = next((REPO / "tests/snapshots/stress/1-26495642").glob("stress-*-price-down-20.json"))
    (tmp_path / f"stress-{market}-price-down-20.json").write_text(stored.read_text())
    with pytest.raises(ValueError, match="another market"):
        build(tmp_path, market, NOW)


def test_the_report_validates_against_the_committed_schema(capsys):
    committed = REPO / "src" / "riskdesk" / "schema" / "market-report.schema.json"
    assert main(["report-schema"]) == 0
    assert capsys.readouterr().out == committed.read_text() == json_schema()
    schema = json.loads(committed.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    document = json.loads(dumps(approve(_incident(), "a reviewer", NOW)))
    jsonschema.validate(document, schema)
    del document["disclaimer"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(document, schema)


def test_a_report_can_be_verified_as_one_file():
    todo = plan({"report": json.loads(dumps(_incident()))})
    assert len(todo.calls) > 50 and not todo.inconsistent
    assert {call.block for call in todo.calls} >= {23665071}


def test_approval_records_the_reviewer_and_the_content():
    draft = _incident()
    assert why_not_publishable(draft) == "it is a draft: no one has approved it"
    approved = approve(draft, " Ada ", NOW, note="read against the scoreboard")
    assert approved.status == "approved" and approved.approval is not None
    assert approved.approval.reviewer == "Ada" and approved.approval.approved_at == NOW
    assert approved.approval.content_sha256 == content_sha256(draft) == content_sha256(approved)
    assert why_not_publishable(approved) is None
    with pytest.raises(ValueError, match="reviewer"):
        approve(draft, "  ", NOW)


def test_a_report_changed_after_approval_is_no_longer_publishable():
    approved = approve(_incident(), "Ada", NOW)
    softened = approved.model_copy(update={"findings": approved.findings[1:]})
    assert why_not_publishable(softened) == "its content changed after it was approved"
    claimed = _incident().model_copy(update={"status": "approved"})
    assert why_not_publishable(claimed) == "it is a draft: no one has approved it"


def test_report_and_approve_commands_round_trip(tmp_path, capsys):
    market = next(INCIDENT.glob("market-*.json")).stem.removeprefix("market-")
    out = tmp_path / "reports" / "r.json"
    built = ["report", str(INCIDENT), market, "--out", str(out)]
    assert main([*built, "--generated-at", "2026-12-21T01:00:00"]) == 0
    assert "draft report, block 23665071: severity high" in capsys.readouterr().err
    assert MarketReport.model_validate_json(out.read_text()) == _incident()

    assert main(["approve", str(out), "--reviewer", "Ada", "--at", "2026-12-21T02:00:00"]) == 0
    stored = MarketReport.model_validate_json(out.read_text())
    assert why_not_publishable(stored) is None and stored.approval.reviewer == "Ada"

    assert main(["report", str(tmp_path), market]) == 3
    assert "cannot build the report" in capsys.readouterr().err
    (tmp_path / "bad.json").write_text("{}")
    assert main(["approve", str(tmp_path / "bad.json"), "--reviewer", "Ada"]) == 3
