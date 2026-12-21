"""The stress runner on a real Anvil fork fed from a recording: no network.

The recording holds every answer an archive node gave when the committed results were
made. Anvil forks from a local relay that answers from it, so this run does what the live
run did: same fork block, same transactions, same liquidations. Needs `anvil` on PATH.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.app.cli import main
from riskdesk.stress.relay import READ_METHODS
from riskdesk.stress.scenario import built_in
from riskdesk.stress.session import stress_market

pytestmark = pytest.mark.integration

CHAIN, BLOCK = 1, 26_495_642
MARKET = "0xbc99de6a88904cd0e69042ad6f266e63182801f030c636507c3caf590ffd84fe"
STORED = Path(__file__).resolve().parents[1] / "snapshots" / "stress" / f"{CHAIN}-{BLOCK}"
RECORDING = STORED / "recording.json"
#: Steakhouse USDC, a MetaMorpho vault that supplies 29% of this market at the block.
VAULT = "0xbeef01735c132ada46aa9aa4c54623caa92a64cb"
SCENARIOS = {scenario.name: scenario for scenario in built_in()}


def stored(name: str) -> str:
    return (STORED / f"stress-{MARKET}-{name}.json").read_text()


@pytest.fixture(scope="module")
def anvil() -> str:
    path = shutil.which("anvil")
    if path is None:
        pytest.fail("anvil not found on PATH; install Foundry (see .tool-versions)")
    return path


@pytest.fixture(scope="module")
def results(anvil) -> dict[str, dict]:
    """Every built-in scenario, run once from the recording."""
    run, cost = stress_market(
        ReplayRpc.load(RECORDING),
        CHAIN,
        BLOCK,
        MARKET,
        list(SCENARIOS.values()),
        vaults=[VAULT],
        anvil=anvil,
    )
    assert cost["requests_from_forks"] > 0
    return {result["scenario"]["name"]: result for result in run}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_the_same_block_and_scenario_give_the_stored_result(results, name):
    assert json.dumps(results[name], indent=1, sort_keys=True) + "\n" == stored(name)
    assert results[name]["fork_block"] == BLOCK
    assert results[name]["scenario"]["sha256"] == SCENARIOS[name].digest()


def test_a_second_run_gives_the_same_result(results, anvil):
    again, _ = stress_market(
        ReplayRpc.load(RECORDING),
        CHAIN,
        BLOCK,
        MARKET,
        [SCENARIOS["price-down-20"]],
        vaults=[VAULT],
        anvil=anvil,
    )
    assert again[0] == results["price-down-20"]


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_the_totals_are_the_sums_of_what_happened(results, name):
    result = results[name]
    totals, done, left = result["totals"], result["liquidations"], result["left_unhealthy"]
    assert totals["liquidations"] == len(done)
    assert totals["positions_left_unhealthy"] == len(left)
    assert (
        totals["positions_healthy"] + totals["positions_closed"] + len(left)
        == result["before"]["open_positions"]
    )
    assert int(totals["debt_repaid"]) == sum(int(item["repaid_assets"]) for item in done)
    assert int(totals["collateral_liquidated"]) == sum(int(item["seized_assets"]) for item in done)
    assert int(totals["shortfall_unrealised"]) == sum(int(item["shortfall"]) for item in left)
    # The market's debt fell by what was repaid and what was written off, and by no more.
    fall = int(result["before"]["borrow_assets"]) - int(result["after"]["borrow_assets"])
    paid = int(totals["debt_repaid"]) + int(totals["bad_debt_realised"])
    assert 0 <= paid - fall <= int(result["before"]["borrow_assets"]) // 1_000
    for item in done:
        assert int(item["sale_proceeds"]) >= int(item["repaid_assets"])  # it paid
    for item in left:
        assert item["reason"]


def test_a_deeper_fall_leaves_more_positions_unhealthy(results):
    def unhealthy(name: str) -> int:
        totals = results[name]["totals"]
        return totals["positions_closed"] + totals["positions_left_unhealthy"]

    assert (
        unhealthy("price-down-20") <= unhealthy("btc-december-2026") <= unhealthy("price-down-50")
    )
    assert int(results["price-down-50"]["totals"]["bad_debt_total"]) > 0


def test_less_exit_liquidity_never_liquidates_more(results):
    cut, full = results["exit-liquidity-cut"], results["price-down-20"]
    assert cut["oracle_price_after"] == full["oracle_price_after"]
    assert cut["liquidity_cut"] and not full["liquidity_cut"]
    assert int(cut["totals"]["debt_repaid"]) <= int(full["totals"]["debt_repaid"])


def test_a_vault_bears_its_share_of_the_loss(results):
    for result in results.values():
        (vault,) = result["vaults"]
        supplied, supply = int(vault["supplied_before"]), int(result["before"]["supply_assets"])
        assert 0 < supplied < supply
        expected = int(result["totals"]["bad_debt_total"]) * supplied // supply
        assert abs(int(vault["loss"]) - expected) <= 1
    assert int(results["price-down-50"]["vaults"][0]["loss"]) > 0
    assert results["price-down-20"]["vaults"][0]["loss"] == "0"


def test_the_recording_holds_reads_only_and_no_endpoint():
    text = RECORDING.read_text()
    assert {entry["method"] for entry in json.loads(text)["requests"]} <= READ_METHODS
    assert "infura" not in text and "/v3/" not in text and "http" not in text


def test_the_command_replays_a_recording(tmp_path, capsys, anvil):
    run = ["stress", MARKET, "--chain-id", str(CHAIN), "--block", str(BLOCK)]
    run += ["--scenario", "price-down-20", "--replay", str(RECORDING), "--out", str(tmp_path)]
    assert main([*run, "--anvil", anvil, "--vault", VAULT.upper().replace("X", "x")]) == 0
    written = tmp_path / f"{CHAIN}-{BLOCK}" / f"stress-{MARKET}-price-down-20.json"
    assert written.read_text() == stored("price-down-20")
    assert "price-down-20: " in capsys.readouterr().out


def test_a_request_the_recording_lacks_fails_the_run(tmp_path, capsys, anvil):
    run = ["stress", MARKET, "--chain-id", str(CHAIN), "--block", str(BLOCK + 1)]
    run += ["--replay", str(RECORDING), "--out", str(tmp_path), "--anvil", anvil]
    assert main(run) == 3
    assert "not in the recording" in capsys.readouterr().err
