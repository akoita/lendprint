"""Queued vault changes, read and run on the revm fork, from a recording.

The recording is a local Anvil chain (chain id 1) where the released Morpho Blue and
MetaMorpho V1.1 code was deployed and four changes were queued: a cap on a new market, a
lower timelock, a new guardian, and the removal of a market that still holds 300 of the
vault's 1000 tokens. It is not a past change on Ethereum: that case needs an archive node
to record. The contracts and the calls are the real ones; the markets, tokens and amounts
are made up. ``docs/features/risk-monitoring/queued-changes.md`` says how it was made.

Needs the ``lendprint-sim`` binary (``make sim``): a missing binary fails the test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.app.cli import main
from riskdesk.queued import ANYONE, queued_changes, read_queued, read_vault, render
from riskdesk.stress.relay import Relay
from riskdesk.stress.revm_fork import RevmFork, find_sim

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
RECORDING = REPO / "tests" / "snapshots" / "queued" / "local-metamorpho-v1.1.rpc.json"
CHAIN, BLOCK = 1, 31
VAULT = "0x0dcd1bf9a1b36ce34237eeafef220932846bcd82"
MARKET_A = "0x7bcb397b38809773b05c61da1d73ab490ead02de89551ed51214b2cb2960dbbd"
NEW_MARKET = "0xfc15547710b8aea903aee2dd03af273c6d44043085b0576d5145b256a5adbe2a"
REMOVED = "0xdef5a2ab704c87952a3b3f983d5d2729c8ee23f832225d418c76367f21ed187a"
TOKEN = 10**18


@pytest.fixture(scope="module")
def sim() -> str:
    try:
        return find_sim()
    except Exception as exc:  # noqa: BLE001 - the message names the fix
        pytest.fail(f"lendprint-sim is needed: {exc}")


@pytest.fixture(scope="module")
def result(sim: str):  # type: ignore[no-untyped-def]
    upstream = ReplayRpc.load(RECORDING)
    with Relay(upstream) as relay:
        return queued_changes(
            upstream,
            CHAIN,
            BLOCK,
            VAULT,
            lambda: RevmFork(relay.url, BLOCK, CHAIN, sim),
            "revm",
        )


def test_every_queued_change_is_found_with_its_time() -> None:
    evm = EvmReader(ReplayRpc.load(RECORDING), CHAIN, BLOCK)
    vault = read_vault(evm, VAULT)
    queued = read_queued(evm, vault)
    assert [(q.kind, q.market_id) for q in queued] == [
        ("timelock", None),
        ("guardian", None),
        ("cap", NEW_MARKET),
        ("removal", REMOVED),
    ]
    stamp = evm.block_timestamp()
    # Every change was submitted in the last blocks, under a two-day timelock.
    for change in queued:
        assert stamp < change.valid_at <= stamp + 172_800
    timelock, guardian, cap, _ = queued
    assert (timelock.current, timelock.proposed) == ("172800", "86400")
    assert guardian.proposed == "0x2222222222222222222222222222222222222222"
    assert (cap.current, cap.proposed) == ("0", str(500 * TOKEN))


def test_each_change_is_run_alone_and_its_diff_is_exact(result) -> None:  # type: ignore[no-untyped-def]
    assert result.not_simulated == []
    by_rule = {a.rule: a for a in result.alerts}
    assert set(by_rule) == {"queued.timelock", "queued.guardian", "queued.cap", "queued.removal"}

    timelock = by_rule["queued.timelock"]
    assert [(d.label, d.before, d.after) for d in timelock.differences] == [
        ("timelock (s)", "172800", "86400")
    ]
    guardian = by_rule["queued.guardian"]
    assert [(d.label, d.after) for d in guardian.differences] == [
        ("guardian", "0x2222222222222222222222222222222222222222")
    ]

    cap = by_rule["queued.cap"]
    assert cap.severity == "medium"
    assert [(d.label, d.before, d.after) for d in cap.differences] == [
        ("withdraw queue", f"{MARKET_A},{REMOVED}", f"{MARKET_A},{REMOVED},{NEW_MARKET}"),
        ("cap of 0xfc155477", "absent", str(500 * TOKEN)),
        ("supply in 0xfc155477", "absent", "0"),
    ]
    assert "no report: its checks were not run" in cap.message

    removal = by_rule["queued.removal"]
    assert removal.severity == "high"
    assert [(d.label, d.before, d.after) for d in removal.differences] == [
        ("withdraw queue", f"{MARKET_A},{REMOVED}", MARKET_A),
        ("cap of 0xdef5a2ab", "0", "absent"),
        ("supply in 0xdef5a2ab", str(300 * TOKEN), "absent"),
    ]
    # MetaMorpho V1.1 keeps reporting the lost assets: the share price hides the loss.
    assert "3000.00 bps" in removal.message
    assert "share price does not show the loss" in removal.message


def test_alerts_name_when_the_change_can_run(result) -> None:  # type: ignore[no-untyped-def]
    for alert, change in zip(result.alerts, result.queued, strict=True):
        assert alert.executable_at.endswith("Z")
        assert alert.executable_at in alert.message
        assert alert.evidence == change.evidence
    assert ANYONE not in render(result)


def test_cli_replays_the_recording(sim: str, tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    markdown = tmp_path / "queued.md"
    outbox = tmp_path / "alerts.jsonl"
    status = main(
        [
            "queued",
            VAULT,
            "--chain-id",
            str(CHAIN),
            "--block",
            str(BLOCK),
            "--replay",
            str(RECORDING),
            "--sim",
            sim,
            "--markdown",
            str(markdown),
            "--outbox",
            str(outbox),
        ]
    )
    assert status == 1  # alerts
    output = json.loads(capsys.readouterr().out)
    assert [a["rule"] for a in output["alerts"]] == [
        "queued.timelock",
        "queued.guardian",
        "queued.cap",
        "queued.removal",
    ]
    assert "## high: queued.removal" in markdown.read_text()
    # The outbox is what check-move --alerts reads: one alert per line, with its age.
    lines = [json.loads(line) for line in outbox.read_text().splitlines()]
    assert [line["rule"] for line in lines] == [a["rule"] for a in output["alerts"]]
    assert all(line["observed_at"].endswith("Z") and line["vault"] == VAULT for line in lines)
