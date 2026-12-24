"""The guard backtest is regenerated from the stored documents and must match what is committed."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from riskdesk import guard_backtest
from riskdesk.guard import Mandate

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / "tests" / "snapshots" / "backtest"
PAGE = REPO / "docs" / "features" / "risk-monitoring" / "guard-backtest.md"
MANDATE = Mandate.model_validate_json((REPO / "config" / "mandate.example.json").read_text())


@pytest.fixture(scope="module")
def stored() -> dict:
    return json.loads((ROOT / "guard.json").read_text())


@pytest.fixture(scope="module")
def result(stored) -> dict:
    return guard_backtest.run(ROOT, MANDATE, datetime.fromisoformat(stored["generated_at"]))


def test_the_committed_result_and_page_are_what_the_command_makes(stored, result):
    assert guard_backtest.dumps(result) == (ROOT / "guard.json").read_text()
    command = (
        "uv run riskdesk backtest-guard tests/snapshots/backtest --mandate "
        f"config/mandate.example.json --generated-at {stored['generated_at']} "
        "--page docs/features/risk-monitoring/guard-backtest.md"
    )
    assert guard_backtest.render(result, command) == PAGE.read_text()


def test_the_stop_rule_follows_the_misses(result):
    r = result["result"]
    assert r["incidents_missed"] == r["incidents"] - r["incidents_stopped"]
    expected = "stop" if r["incidents_missed"] > guard_backtest.MISSES_ALLOWED else "continue"
    assert r["stop_rule_verdict"] == expected
    assert r["markets"] >= 15  # the coverage #50 asks for


def test_every_incident_market_and_healthy_market_was_read(result):
    assert all(m["read"] for i in result["incidents"] for m in i["markets"])
    assert result["result"]["healthy_markets_read"] == len(result["healthy"]["markets"])


def test_a_stop_always_names_the_check_that_stopped_it(result):
    markets = [m for i in result["incidents"] for m in i["markets"]]
    markets += result["healthy"]["markets"]
    for market in markets:
        assert (market["verdict"] == "stop") == bool(market["stop_checks"]), market["market_id"]
