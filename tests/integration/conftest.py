"""A real Anvil chain with a deployed test aggregator, for adapter tests.

Needs `anvil` and `forge` on PATH (Foundry, pinned in .tool-versions). A missing binary
fails the test: a skip in the pull-request path counts as a failure.
"""

from __future__ import annotations

import re
import shutil
import socket
import subprocess
from pathlib import Path

import httpx
import pytest

from tests.common.waiting import wait_until

REPO = Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "contracts" / "cross-chain"
# Anvil's first default account: public by design, allowlisted in .gitleaks.toml.
ANVIL_KEY0 = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _require(binary: str) -> str:
    path = shutil.which(binary)
    if path is None:
        pytest.fail(f"{binary} not found on PATH; install Foundry (see .tool-versions)")
    return path


@pytest.fixture(scope="session")
def anvil_url():
    port = _free_port()
    proc = subprocess.Popen(
        [_require("anvil"), "--port", str(port), "--silent"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"

    def ready() -> bool:
        try:
            httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []})
            return True
        except httpx.TransportError:
            return False

    wait_until(ready, timeout=30, interval=0.2, description="anvil to answer")
    yield url
    proc.terminate()
    proc.wait(timeout=10)


def _forge(*args: str) -> str:
    result = subprocess.run(
        [_require("forge"), *args], cwd=CONTRACTS, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        pytest.fail(f"forge {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout


@pytest.fixture(scope="session")
def deploy_aggregator(anvil_url):
    """Returns a function that deploys a TestAggregator and returns its address."""

    def deploy(decimals: int, answer: int) -> str:
        out = _forge(
            "create",
            "test/lending/OracleTestDoubles.sol:TestAggregator",
            "--rpc-url",
            anvil_url,
            "--private-key",
            ANVIL_KEY0,
            "--broadcast",
            "--constructor-args",
            str(decimals),
            str(answer),
        )
        match = re.search(r"Deployed to: (0x[0-9a-fA-F]{40})", out)
        if not match:
            pytest.fail(f"no address in forge create output:\n{out}")
        return match.group(1)

    return deploy
