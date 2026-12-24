"""The guard's checks on a deposit simulated on a fork.

The fixture is the simulation of a 100,000 USDC deposit into cbBTC / USDC (market
0xbc99de6a) at block 26,495,642, under the December 2026 fall, run by the revm engine
from the stress recording. ``tests/integration/test_revm_fork.py`` makes it again.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.guard import Mandate, Move, Source, check_market_move, simulation_checks
from riskdesk.mcp_server import Catalogue, Desk, check_move

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
SIMULATION = json.loads((REPO / "tests/snapshots/guard/simulation-1-26495642.json").read_text())
NOW = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)
WBTC_USDC = "0x3a85e619751152991742810df6ec69ce473daef99e28a64ab2340d7b7ccfee49"


def _by_check(checks):
    return {c.check: c for c in checks}


def test_the_december_fall_stops_the_deposit_on_debt_nobody_could_clear():
    checks = _by_check(simulation_checks(SIMULATION, Mandate()))

    stuck = checks["simulation.stuck_debt"]
    assert stuck.verdict == "stop"
    assert "6279.47 bps" in stuck.message and "6 positions" in stuck.message
    assert stuck.evidence == ("simulation/scenarios/0/stuck_debt_bps_of_supply",)
    # The loss on the deposit itself is small: the oracle still values the collateral.
    assert checks["simulation.loss"].verdict == "go"
    assert checks["simulation.loss"].detail["loss_bps"] == "17.73"
    assert checks["simulation.exit"].verdict == "go"  # the deposit can still leave at once


def test_a_mandate_that_tolerates_stuck_debt_lets_it_through():
    lax = Mandate(max_stuck_debt_bps=10_000)

    assert {c.verdict for c in simulation_checks(SIMULATION, lax)} == {"go"}


def test_a_loss_above_the_limit_stops():
    strict = Mandate(max_loss_bps=10, max_stuck_debt_bps=10_000)

    assert _by_check(simulation_checks(SIMULATION, strict))["simulation.loss"].verdict == "stop"


def test_a_deposit_that_cannot_leave_at_once_needs_a_person():
    stuck = json.loads(json.dumps(SIMULATION))
    stuck["scenarios"][0]["exit_now_bps"] = "4200.00"

    lax = Mandate(max_stuck_debt_bps=10_000)
    assert _by_check(simulation_checks(stuck, lax))["simulation.exit"].verdict == "ask"


def test_a_simulation_joins_the_market_verdict_and_is_returned():
    catalogue, _ = Catalogue.load(REPO / "reports")
    mandate = Mandate(max_amount={"0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": 10**12})
    move = Move(chain_id=1, action="deposit", market_id=WBTC_USDC, amount=10**10)
    source = Source(catalogue.get(1, WBTC_USDC, None).data, live=False)

    answer = check_market_move(move, mandate, source, [], NOW, SIMULATION).to_json()

    assert answer["verdict"] == "stop"
    assert answer["simulation"]["fork_block"] == 26495642
    assert any(r["check"] == "simulation.stuck_debt" for r in answer["reasons"])


def test_a_mandate_that_asks_for_a_simulation_needs_a_person_without_a_node():
    catalogue, _ = Catalogue.load(REPO / "reports")
    mandate = Mandate(
        max_amount={"0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": 10**12},
        simulate_scenarios=("btc-december-2026",),
    )
    desk = Desk(catalogue, None, now=lambda: NOW, mandate=mandate)
    move = Move(chain_id=1, action="deposit", market_id=WBTC_USDC, amount=10**10)

    result, _ = check_move(desk, move)

    unavailable = [r for r in result["reasons"] if r["check"] == "simulation.unavailable"]
    assert unavailable and unavailable[0]["verdict"] == "ask"
    assert "no RPC URL" in unavailable[0]["message"]
