"""A queued cap that really happened, replayed from its recording.

On 2026-09-08 the Re7 WETH MetaMorpho vault on Ethereum queued a cap of 10,000 WETH on a
market it did not hold (transaction 0x08bc3941…7821). The recording holds what an archive
node answered at block 25931745, the block after; `scripts/fixtures/record_queued_mainnet.py`
found the case and made it. The stored result is what `riskdesk queued` printed then.

Needs the ``lendprint-sim`` binary (``make sim``): a missing binary fails the test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.stress.revm_fork import find_sim

pytestmark = pytest.mark.integration

STORED = Path(__file__).resolve().parents[2] / "tests" / "snapshots" / "queued" / "mainnet"
STEM = "1-25931745-0x78fc2c2ed1a4cdb5"
VAULT = "0x78fc2c2ed1a4cdb5402365934ae5648adad094d0"
MARKET = "0xd0e50cdac92fe2172043f5e0c36532c6369d24947e40968f34a5e8819ca9ec5d"


@pytest.fixture(scope="module")
def sim() -> str:
    try:
        return find_sim()
    except Exception as exc:  # noqa: BLE001 - the message names the fix
        pytest.fail(f"lendprint-sim is needed: {exc}")


def test_the_past_queued_cap_gives_the_stored_alert(sim, capsys):
    status = main(
        [
            "queued", VAULT, "--chain-id", "1", "--block", "25931745", "--scan-blocks", "7200",
            "--replay", str(STORED / f"{STEM}.rpc.json"), "--sim", sim,
        ]
    )  # fmt: skip

    printed = json.loads(capsys.readouterr().out)
    assert status == 1
    assert printed == json.loads((STORED / f"{STEM}.result.json").read_text())
    (alert,) = printed["alerts"]
    assert alert["rule"] == "queued.cap" and alert["market_id"] == MARKET
    assert alert["vault_name"] == "Re7 WETH"
    assert alert["executable_at"] == "2026-09-11T09:26:23Z"
    # Run on the fork: the accepted cap puts the market in the withdraw queue, empty.
    by_label = {d["label"]: (d["before"], d["after"]) for d in alert["differences"]}
    assert by_label["cap of 0xd0e50cda"] == ("absent", str(10_000 * 10**18))
    assert by_label["supply in 0xd0e50cda"] == ("absent", "0")
    assert by_label["withdraw queue"][1].endswith(MARKET)


def test_the_recording_names_no_node():
    text = (STORED / f"{STEM}.rpc.json").read_text()
    assert "http" not in text
