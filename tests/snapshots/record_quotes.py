"""Record sale quote documents for the exit check's tests. A maintainer tool.

    RISKDESK_RPC_URL_1=... RISKDESK_RPC_URL_8453=... uv run python -m tests.snapshots.record_quotes

Each recorded market in ``tests.snapshots.record`` is quoted once at the chain's latest
block and written to tests/snapshots/quotes/ with every RPC request and answer, so a test
can rebuild the document with no network. Re-record only on purpose: pool depth changes
with the chain, and the tests name what the quotes hold.

    uv run python -m tests.snapshots.record_quotes --replay

rewrites every quote document from its recording, with no network.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from riskdesk.adapters.jsonrpc import JsonRpc, RecordingRpc, ReplayRpc
from riskdesk.adapters.market_quote import read_market_quote
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import dumps
from tests.snapshots.record import SNAPSHOTS

HERE = Path(__file__).resolve().parent / "quotes"

#: The idle market has no collateral to sell.
IDLE = "0xe2ef7a07bb2d2b16f5c6a47aa41afe13f44951376cc53ff2c51f31ddf84f6974"
MARKETS = [(c, t) for c, kind, t, _ in SNAPSHOTS if kind == "market" and t != IDLE]


def path_for(chain_id: int, market_id: str) -> Path:
    return HERE / str(chain_id) / f"market-{market_id[:18]}"


def record(chain_id: int, market_id: str, block: int | None) -> int:
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        sys.exit(f"set RISKDESK_RPC_URL_{chain_id}")
    rpc = RecordingRpc(JsonRpc(url, timeout=60))
    evm = open_chain(rpc, chain_id, block)
    document = read_market_quote(evm, market_id)
    base = path_for(chain_id, market_id)
    rpc.save(base.with_suffix(".quote.rpc.json"), chain_id=chain_id, block=evm.block)
    base.with_suffix(".quote.json").write_text(dumps(document))
    print(f"{base.name}: block {evm.block}, {evm.requests} requests")
    return evm.block


def replay(chain_id: int, market_id: str) -> None:
    base = path_for(chain_id, market_id)
    meta = json.loads(base.with_suffix(".quote.rpc.json").read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    base.with_suffix(".quote.json").write_text(dumps(read_market_quote(evm, market_id)))
    print(f"{base.name}: replayed at block {meta['block']}")


if __name__ == "__main__":
    pinned: dict[int, int] = {}
    for chain, market in MARKETS:
        if "--replay" in sys.argv[1:]:
            replay(chain, market)
        else:
            pinned[chain] = record(chain, market, pinned.get(chain))
