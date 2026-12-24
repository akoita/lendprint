#!/usr/bin/env python3
"""Find a past queued cap on a MetaMorpho vault on Ethereum and record `riskdesk queued` on it.

Needs an archive node in RISKDESK_RPC_URL_1 and the built `lendprint-sim`. It reads only.
For each vault below it scans `SubmitCap` events over the last LOOKBACK blocks, keeps those
whose cap was still pending in the block after the submission, and prefers the newest one
that opens a market the vault did not hold. It then runs `riskdesk queued --record` at that
block and writes, into the output directory:

    <chain>-<block>-<vault prefix>.rpc.json   the recording (requests and answers only)
    <chain>-<block>-<vault prefix>.result.json  what the command printed
    chosen.json                                 the vault, block and event it picked

Usage: uv run python scripts/fixtures/record_queued_mainnet.py <output directory>
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.jsonrpc import JsonRpc, RpcError
from riskdesk.app.cli import main
from riskdesk.queued import SUBMIT_CAP

CHAIN = 1
#: About 120 days of 12-second blocks.
LOOKBACK = 864_000
#: Blocks per `eth_getLogs`, and the smallest span tried when the node refuses one.
SPAN, MIN_SPAN = 10_000, 500
#: Seconds the search may take before the best candidate so far is recorded.
BUDGET = 15 * 60
PACE = float(os.environ.get("RISKDESK_RPC_PACE", "0.25"))
#: MetaMorpho vaults on Ethereum. One that does not answer as a vault is skipped.
VAULTS = [
    "0xbeef01735c132ada46aa9aa4c54623caa92a64cb",
    "0xbeeff2c5bf38f90e3482a8b19f12e5a6d2fca757",
    "0xbeef047a543e45807105e51a8bbefcc5950fcfba",
    "0xdd0f28e19c1780eb6396170735d45153d261490d",
    "0x2371e134e3455e0593363cbf89d3b6cf53740618",
    "0x78fc2c2ed1a4cdb5402365934ae5648adad094d0",
    "0xd63070114470f685b75b74d60eec7c1113d33a3d",
    "0x9a8bc3b04b7f3d87cfc09ba407dced575f2d61d8",
    "0x38989bba00bdf8181f4082995b3deae96163ac5d",
    "0x2c25f6c25770ffec5959d34b94bf898865e5d6b1",
]


def scan(
    rpc: JsonRpc, vault: str, first: int, last: int, deadline: float
) -> list[dict[str, object]]:
    """`SubmitCap` logs of ``vault``, newest span first, one request each (the node's own
    error shows, which a batch hides). A span the node refuses is halved down to MIN_SPAN."""
    logs: list[dict[str, object]] = []
    spans = [(max(first, end - SPAN + 1), end) for end in range(last, first - 1, -SPAN)]
    while spans and time.monotonic() < deadline:
        a, b = spans.pop(0)
        query = {"address": vault, "topics": [SUBMIT_CAP], "fromBlock": hex(a), "toBlock": hex(b)}
        try:
            answer = rpc.call("eth_getLogs", [query])
        except RpcError as exc:
            if b - a + 1 <= MIN_SPAN:
                print(f"{vault}: blocks {a}-{b} skipped: {exc}", file=sys.stderr)
                continue
            middle = (a + b) // 2
            spans[:0] = [(middle + 1, b), (a, middle)]
            continue
        if isinstance(answer, list):
            logs += answer
    return logs


def candidates(
    evm: EvmReader, rpc: JsonRpc, vault: str, deadline: float
) -> list[dict[str, object]]:
    """Every `SubmitCap` in the window whose cap was pending one block later."""
    found = []
    for log in scan(rpc, vault, evm.block - LOOKBACK, evm.block, deadline):
        topics = log.get("topics")
        if not isinstance(topics, list) or len(topics) < 3:
            continue
        block = int(str(log["blockNumber"]), 16) + 1
        market_id = str(topics[2]).lower()
        at = evm.at(block)
        pending = at.call(vault, "pendingCap(bytes32)", ["uint192", "uint64"], [market_id])
        if not (pending.ok and pending.values and int(str(pending.values[1]))):
            continue
        config = at.call(vault, "config(bytes32)", ["uint184", "bool", "uint64"], [market_id])
        new_market = bool(config.ok and config.values and not config.values[1])
        found.append(
            {
                "vault": vault,
                "block": block,
                "market_id": market_id,
                "new_market": new_market,
                "transaction": str(log.get("transactionHash")),
            }
        )
    return found


def run(out: Path) -> int:
    url = os.environ.get(f"RISKDESK_RPC_URL_{CHAIN}")
    if not url:
        print(f"error: set RISKDESK_RPC_URL_{CHAIN} to an archive node", file=sys.stderr)
        return 2
    rpc = JsonRpc(url, timeout=60, min_interval=PACE, backoff=(1, 3, 9, 20, 40, 60))
    head = int(str(rpc.call("eth_blockNumber", [])), 16)
    evm = EvmReader(rpc, CHAIN, head - 100)
    scanner = JsonRpc(url, timeout=60, min_interval=PACE, backoff=(1, 3))
    deadline = time.monotonic() + BUDGET
    found: list[dict[str, object]] = []
    for vault in VAULTS:
        try:
            here = candidates(evm, scanner, vault, deadline)
        except RpcError as exc:
            print(f"{vault}: skipped: {exc}", file=sys.stderr)
            continue
        print(f"{vault}: {len(here)} queued caps in the window", file=sys.stderr)
        found += here
        if any(c["new_market"] for c in found) or time.monotonic() > deadline:
            break
    if not found:
        print("error: no queued cap found on any vault in the window", file=sys.stderr)
        return 1
    chosen = max(found, key=lambda c: (bool(c["new_market"]), int(str(c["block"]))))
    out.mkdir(parents=True, exist_ok=True)
    vault, block = str(chosen["vault"]), int(str(chosen["block"]))
    stem = f"{CHAIN}-{block}-{vault[:18]}"
    (out / "chosen.json").write_text(json.dumps(chosen | {"candidates": len(found)}, indent=1))
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        status = main(
            [
                "queued", vault, "--chain-id", str(CHAIN), "--block", str(block),
                "--pace", str(PACE), "--scan-blocks", "7200",
                "--record", str(out / f"{stem}.rpc.json"),
            ]
        )  # fmt: skip
    (out / f"{stem}.result.json").write_text(printed.getvalue())
    print(f"chosen {vault} at block {block}; riskdesk queued exited {status}", file=sys.stderr)
    return 0 if status in (0, 1) else status


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
