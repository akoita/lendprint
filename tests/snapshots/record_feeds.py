"""Record feed update histories for the liveness check's tests. A maintainer tool, not a test.

    RISKDESK_RPC_URL_1=... uv run python -m tests.snapshots.record_feeds

Each entry in FEEDS is read once at the chain's latest block and written to
tests/snapshots/feeds/ as a history document. Entries marked for replay also keep every
RPC request and answer, so a test can rebuild the document with no network. Re-record
only on purpose: the documents change with the chain, and the tests name what they hold.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from riskdesk.adapters.feed_history import DAY, read_feed_history
from riskdesk.adapters.jsonrpc import JsonRpc, RecordingRpc
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import dumps

HERE = Path(__file__).resolve().parent / "feeds"

# (chain id, feed, days, keep the RPC recording, why it is here)
FEEDS: list[tuple[int, str, int, bool, str]] = [
    (1, "0xf4030086522a5beea4988f8ca5b36dbc97bee88c", 16, False, "BTC / USD: updates all week"),
    (1, "0xfdfd9c85ad200c506cf9e21f1fd8dd01932fbb23", 30, False, "WBTC / BTC: one update a day"),
    (1, "0x8fffffd4afb6115b954bd326cbe7b4ba576818f6", 30, True, "USDC / USD: one update a day"),
    (1, "0xb49f677943bc038e9857d61e7d053caa2c1734c1", 30, False, "EUR / USD: market hours"),
    (1, "0x7c4561bb0f2d6947beda10f667191f6026e7ac0c", 30, True, "Pyth port: stale, no rounds"),
    (1, "0xc5774412dbd3734a5925936f320ee91a2940488d", 30, False, "Pyth port: fresh, no rounds"),
]


def path_for(chain_id: int, feed: str) -> Path:
    return HERE / str(chain_id) / f"feed-{feed[:18]}"


def record(chain_id: int, feed: str, days: int, keep: bool, block: int | None) -> int:
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        sys.exit(f"set RISKDESK_RPC_URL_{chain_id}")
    rpc = RecordingRpc(JsonRpc(url, timeout=60))
    evm = open_chain(rpc, chain_id, block)
    document = read_feed_history(evm, feed, days * DAY)
    base = path_for(chain_id, feed)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".history.json").write_text(dumps(document))
    if keep:
        rpc.save(
            base.with_suffix(".rpc.json"), chain_id=chain_id, block=evm.block, feed=feed, days=days
        )
    print(f"{base.name}: block {evm.block}, {evm.requests} requests")
    return evm.block


if __name__ == "__main__":
    pinned: dict[int, int] = {}
    for chain_id, feed, days, keep, _why in FEEDS:
        pinned[chain_id] = record(chain_id, feed, days, keep, pinned.get(chain_id))
