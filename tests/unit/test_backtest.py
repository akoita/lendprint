"""The backtest scoreboard: regenerated from the stored documents, byte for byte."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.backtest import (
    CHECKS,
    HIGH,
    Cases,
    document_path,
    dumps,
    evaluate,
    render,
    scoreboard,
)
from riskdesk.checks.report import SEVERITIES

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / "tests" / "snapshots" / "backtest"
PAGE = REPO / "docs" / "features" / "risk-monitoring" / "backtest-scoreboard.md"
COMMAND = (
    "uv run riskdesk backtest tests/snapshots/backtest "
    "--page docs/features/risk-monitoring/backtest-scoreboard.md"
)


@pytest.fixture(scope="module")
def cases() -> Cases:
    return Cases.model_validate_json((ROOT / "cases.json").read_text())


@pytest.fixture(scope="module")
def board() -> dict:
    return scoreboard(ROOT)


def test_the_committed_scoreboard_is_what_the_command_writes(board):
    assert (ROOT / "scoreboard.json").read_text() == dumps(board)
    assert PAGE.read_text() == render(board, COMMAND)


def test_the_scoreboard_is_the_same_on_every_run(board):
    assert dumps(scoreboard(ROOT)) == dumps(board)


def test_every_incident_is_pinned_at_least_seven_days_ahead(cases):
    assert len(cases.incidents) == 5
    assert len({incident.id for incident in cases.incidents}) == 5
    for incident in cases.incidents:
        assert incident.happened_at - incident.block_time >= timedelta(days=7), incident.id
        assert incident.sources, incident.id


def test_the_healthy_set_has_fifty_markets_and_none_is_an_incident_market(cases):
    incident_markets = {m.market_id for incident in cases.incidents for m in incident.markets}
    assert len(cases.healthy.markets) == len(set(cases.healthy.markets)) == 50
    assert not incident_markets & set(cases.healthy.markets)


def test_no_stored_document_holds_an_rpc_endpoint():
    """The archive URLs carry an access key. A document holds chain data only."""
    for path in ROOT.rglob("*.json"):
        text = path.read_text()
        assert "infura" not in text.lower() and "/v3/" not in text, path.name


def test_the_counts_come_from_the_findings(board):
    result = board["result"]
    flagged = [
        incident
        for incident in board["incidents"]
        if any(
            SEVERITIES.index(finding["severity"]) >= HIGH
            for market in incident["markets"]
            for finding in market["findings"]
        )
    ]
    assert result["incidents_flagged_high"] == len(flagged)
    assert [i["id"] for i in flagged] == [i["id"] for i in board["incidents"] if i["flagged_high"]]
    read = [m for m in board["healthy"]["markets"] if m["read"]]
    assert result["healthy_markets_read"] == len(read)
    assert result["healthy_markets_with_high"] == sum(1 for m in read if m["high_rules"])
    assert {rule["rule"] for rule in board["rules"]} == {
        rule.id for check in CHECKS for rule in check.RULES
    }


def test_a_miss_stays_on_the_page(board):
    missed = [incident for incident in board["incidents"] if not incident["flagged_high"]]
    page = render(board, COMMAND)
    earlier = [
        incident for incident in board["first_run"]["incidents"] if not incident["flagged_high"]
    ]
    for incident in missed:
        assert f"[{incident['title']}](#{incident['id']})" in page
    # Each miss is named once per run: the first run's misses stay beside this run's.
    assert page.count("none: **missed**") == len(missed) + len(earlier)


def test_the_first_run_is_kept_as_it_was(board):
    """The frozen file is the result of 20 December 2026, with the rules as first written."""
    first = json.loads((ROOT / "first-run.json").read_text())
    assert first["check_versions"] == {
        "backing": "1.0.0",
        "control": "1.0.0",
        "exit": "1.1.0",
        "liveness": "1.0.0",
        "oracle": "1.3.0",
        "supply": "1.0.0",
    }
    assert first["result"]["incidents_flagged_high"] == 3
    assert first["result"]["healthy_markets_with_high"] == 18
    assert board["first_run"]["result"] == first["result"]


def test_a_rule_whose_result_moved_since_the_first_run_is_listed_as_changed(board, cases):
    """Nobody tunes a rule quietly: a different count without an entry in ``changes`` fails."""
    listed = {change.rule for change in cases.changes}
    known = {rule.id for check in CHECKS for rule in check.RULES}
    assert listed <= known
    for rule in board["rules"]:
        now = {key: rule[key] for key in ("severity", "incidents", "healthy_markets")}
        if rule["first_run"] != now:
            assert rule["rule"] in listed, rule["rule"]
        assert rule["changed_after_first_run"] == (rule["rule"] in listed)
    page = render(board, COMMAND)
    for change in cases.changes:
        assert f"| `{change.rule}` | {change.check} |" in page

    # A change names the check version that made it: after the first run's, and not after
    # the version that produced this board.
    def parts(version: str) -> tuple[int, ...]:
        return tuple(int(n) for n in version.split("."))

    for change in cases.changes:
        name, version = change.check.split()
        first, now = board["first_run"]["check_versions"][name], board["check_versions"][name]
        assert parts(first) < parts(version) <= parts(now)


def _one_case(tmp_path: Path, cases: Cases, keep: tuple[str, ...]) -> Path:
    """A backtest directory with the first incident only and the document kinds in ``keep``."""
    incident = cases.incidents[0]
    folder = f"{incident.chain_id}-{incident.block}"
    (tmp_path / folder).mkdir()
    for path in (ROOT / folder).iterdir():
        if path.name.split("-")[0] in keep:
            shutil.copy(path, tmp_path / folder / path.name)
    small = cases.model_copy(
        update={
            "incidents": [incident],
            "healthy": cases.healthy.model_copy(update={"markets": []}),
        }
    )
    (tmp_path / "cases.json").write_text(small.model_dump_json())
    return tmp_path


def test_a_missing_document_is_reported_as_not_evaluated_never_as_passed(tmp_path, cases):
    incident = cases.incidents[0]
    root = _one_case(tmp_path, cases, keep=("market",))
    market = evaluate(root, incident.chain_id, incident.block, incident.markets[0].market_id)
    assert market["documents"] == {
        "feed_histories": f"0 of {market['documents']['feed_histories'].split(' of ')[1]}",
        "control": False,
        "backing": False,
        "supply": False,
        "quote": False,
    }
    assert {"liveness.outage", "control.single_key_role", "exit.sale_below_debt"} <= set(
        market["unevaluated"]
    )
    assert all(
        f["rule"].split(".")[0] in ("oracle", "liveness", "exit") for f in market["findings"]
    )


def test_a_market_that_was_not_read_is_counted_as_not_read(tmp_path, cases):
    root = _one_case(tmp_path, cases, keep=())
    board = scoreboard(root)
    assert board["incidents"][0]["markets"][0] == {
        "market_id": cases.incidents[0].markets[0].market_id,
        "read": False,
        "why": cases.incidents[0].markets[0].why,
    }
    assert board["incidents"][0]["flagged_high"] is False
    assert board["result"]["healthy_high_percent"] is None
    assert board["first_run"] is None  # this directory holds no first run
    page = render(board, "x")
    assert "could not be read at the pinned block" in page and "not recorded" in page


def test_the_command_writes_the_json_and_the_page(tmp_path, cases, capsys):
    root = _one_case(tmp_path, cases, keep=("market",))
    page = tmp_path / "page.md"
    assert main(["backtest", str(root), "--page", str(page)]) == 0
    board = json.loads((root / "scoreboard.json").read_text())
    assert board["result"]["incidents"] == 1
    assert page.read_text().startswith("# Backtest scoreboard\n")
    assert "of 1 incidents flagged high" in capsys.readouterr().err
    assert main(["backtest", str(tmp_path / "nowhere")]) == 3


def test_documents_of_one_case_live_in_one_folder():
    path = document_path(Path("root"), 8453, 12, "feed", "0xABCD")
    assert path == Path("root/8453-12/feed-0xabcd.json")
