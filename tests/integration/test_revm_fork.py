"""The revm engine (``lendprint-sim``) against the Anvil reference, from recordings.

Needs the binary: ``make sim`` builds it (Rust, pinned in .tool-versions). A missing
binary fails the test: a skip in the pull-request path counts as a failure. The Anvil
comparison also needs ``anvil`` on PATH.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.app.cli import main
from riskdesk.stress.move import Fresh, simulate_move
from riskdesk.stress.revm_fork import find_sim
from riskdesk.stress.scenario import built_in
from riskdesk.stress.session import stress_market

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
CHAIN, BLOCK = 1, 26_495_642
MARKET = "0xbc99de6a88904cd0e69042ad6f266e63182801f030c636507c3caf590ffd84fe"
STORED = REPO / "tests" / "snapshots" / "stress" / f"{CHAIN}-{BLOCK}"
RECORDING = STORED / "recording.json"
VAULT = "0xbeef01735c132ada46aa9aa4c54623caa92a64cb"
SCENARIOS = {scenario.name: scenario for scenario in built_in()}
SIMULATION = REPO / "tests" / "snapshots" / "guard" / "simulation-1-26495642.json"
DEPOSIT = 100_000 * 10**6


@pytest.fixture(scope="module")
def sim() -> str:
    try:
        return find_sim()
    except Exception as exc:  # noqa: BLE001 - the message names the fix
        pytest.fail(str(exc))


@pytest.fixture(scope="module")
def anvil() -> str:
    path = shutil.which("anvil")
    if path is None:
        pytest.fail("anvil not found on PATH; install Foundry (see .tool-versions)")
    return path


def test_revm_gives_every_stored_anvil_result_byte_for_byte(sim):
    """The stored results were made by the Anvil fork; revm must make the same."""
    results, cost = stress_market(
        ReplayRpc.load(RECORDING),
        CHAIN,
        BLOCK,
        MARKET,
        list(SCENARIOS.values()),
        vaults=[VAULT],
        engine="revm",
        sim=sim,
    )

    assert cost["engine"] == "revm"
    for result in results:
        name = result["scenario"]["name"]
        stored = json.loads((STORED / f"stress-{MARKET}-{name}.json").read_text())
        assert result == stored, name


def test_several_engines_give_the_stored_results_in_the_order_asked(sim):
    """Scenarios shared over three engines come back as one engine makes them."""
    scenarios = list(SCENARIOS.values())
    results, cost = stress_market(
        ReplayRpc.load(RECORDING),
        CHAIN,
        BLOCK,
        MARKET,
        scenarios,
        vaults=[VAULT],
        engine="revm",
        sim=sim,
        workers=3,
    )

    assert cost["workers"] == 3
    assert [result["scenario"]["name"] for result in results] == [s.name for s in scenarios]
    for result in results:
        name = result["scenario"]["name"]
        stored = json.loads((STORED / f"stress-{MARKET}-{name}.json").read_text())
        assert result == stored, name


def test_anvil_runs_one_engine_and_says_so():
    with pytest.raises(ValueError, match="only the revm engine"):
        stress_market(ReplayRpc.load(RECORDING), CHAIN, BLOCK, MARKET, [], workers=2)


def test_a_simulated_deposit_is_the_same_on_revm_and_on_anvil(sim, anvil):
    scenarios = [SCENARIOS["btc-december-2026"], SCENARIOS["price-down-20"]]
    on = {
        engine: simulate_move(
            Fresh(ReplayRpc.load(RECORDING)),
            CHAIN,
            BLOCK,
            MARKET,
            DEPOSIT,
            scenarios,
            engine=engine,
            anvil=anvil,
            sim=sim,
        )
        for engine in ("revm", "anvil")
    }

    assert on["revm"]["scenarios"] == on["anvil"]["scenarios"]
    assert on["revm"]["unrecorded_reads"] == on["anvil"]["unrecorded_reads"]


def test_the_recorded_incident_market_returns_stop_with_the_simulated_exit(sim, capsys):
    """Acceptance (#48): cbBTC / USDC before the December 2026 fall."""
    argv = [
        "simulate-move", "--chain-id", "1", "--market", MARKET, "--amount", str(DEPOSIT),
        "--block", str(BLOCK), "--recording", str(RECORDING),
        "--scenario", "btc-december-2026",
        "--mandate", str(REPO / "config" / "mandate.example.json"), "--sim", sim,
    ]  # fmt: skip

    assert main(argv) == 2  # stop
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "stop"
    outcome = out["simulation"]["scenarios"][0]
    assert outcome["exit_now_bps"] == "10000.00"
    assert outcome["stuck_debt_bps_of_supply"] == "6279.47"
    assert outcome["sale_slippage_bps"] == "250.47"
    # The stored fixture the unit tests use is this run.
    stored = json.loads(SIMULATION.read_text())
    assert out["simulation"]["scenarios"] == stored["scenarios"]
