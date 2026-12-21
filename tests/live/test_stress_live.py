"""The stress runner on a fork of a real archive node. Needs ``E2E_LIVE=1`` and an archive RPC URL.

Skips loudly otherwise: the pull-request suite runs the same scenario from a recording
(``tests/integration/test_stress_recorded.py``) and never depends on a public node.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from riskdesk.adapters.jsonrpc import JsonRpc
from riskdesk.stress.scenario import built_in
from riskdesk.stress.session import stress_market

pytestmark = pytest.mark.e2e_live

BLOCK = 26_495_642
MARKET = "0xbc99de6a88904cd0e69042ad6f266e63182801f030c636507c3caf590ffd84fe"
VAULT = "0xbeef01735c132ada46aa9aa4c54623caa92a64cb"
STORED = Path(__file__).resolve().parents[1] / "snapshots" / "stress" / f"1-{BLOCK}"


def test_a_live_fork_gives_the_stored_result():
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to fork a public chain")
    url = os.environ.get("RISKDESK_RPC_URL_1")
    if not url:
        pytest.skip("live test: set RISKDESK_RPC_URL_1 to an archive RPC URL")
    anvil = shutil.which("anvil")
    if anvil is None:
        pytest.fail("anvil not found on PATH; install Foundry (see .tool-versions)")
    scenario = next(s for s in built_in() if s.name == "price-down-20")
    node = JsonRpc(url, timeout=60, min_interval=0.4, backoff=(1, 3, 9, 20, 40, 60))
    results, cost = stress_market(node, 1, BLOCK, MARKET, [scenario], vaults=[VAULT], anvil=anvil)
    stored = (STORED / f"stress-{MARKET}-price-down-20.json").read_text()
    assert json.dumps(results[0], indent=1, sort_keys=True) + "\n" == stored
    assert cost["requests_from_forks"] < 5_000
