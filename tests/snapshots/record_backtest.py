"""Read every document the backtest needs, at its pinned block. A maintainer tool.

    RISKDESK_ARCHIVE_RPC_URL_1=... RISKDESK_ARCHIVE_RPC_URL_8453=... \\
        uv run python -m tests.snapshots.record_backtest

It needs archive nodes: the blocks in ``tests/snapshots/backtest/cases.json`` are months
old and public nodes refuse them. The endpoint URLs hold an access key, so they are read
from the environment and never written anywhere: a document holds chain data only.

A document already on disk is kept, so an interrupted run resumes. Each market gets its
configuration, the update history of each feed, the collateral token's control, backing
and supply documents, and a sale quote. A read that fails is logged and skipped: the
scoreboard then shows that check as not read instead of guessing.

Last, each case gets ``afterwards.json``: the market's liquidations and bad debt in the 90
days after the pinned block, from Morpho's ``Liquidate`` events. No check reads it.

    uv run python -m tests.snapshots.record_backtest --healthy 50

ranks the listed markets at the healthy set's block and prints the 50 largest, to paste
into ``cases.json``. It does not edit the file.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from riskdesk.adapters.evm import keccak256
from riskdesk.adapters.feed_history import DAY, read_feed_history
from riskdesk.adapters.jsonrpc import JsonRpc, RpcError
from riskdesk.adapters.market_quote import read_market_quote
from riskdesk.adapters.morpho_api import MorphoApi
from riskdesk.adapters.morpho_discovery import rank_markets
from riskdesk.adapters.token_backing import BackingReader
from riskdesk.adapters.token_control import ControlReader
from riskdesk.adapters.token_supply import read_token_supply
from riskdesk.app.services import morpho_at
from riskdesk.backtest import (
    HISTORY_DAYS,
    SUPPLY_HOURS,
    Afterwards,
    Cases,
    MarketAfterwards,
    afterwards_path,
    document_path,
)
from riskdesk.schema.market_config import dumps

HERE = Path(__file__).resolve().parent / "backtest"

#: ``Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)`` on Morpho.
LIQUIDATE = (
    "0x"
    + keccak256(b"Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)").hex()
)
#: How long after a pinned block the outcome is read: 648,000 Ethereum blocks, 90 days.
AFTER_BLOCKS = 648_000
#: Seconds to wait after each refusal for rate. Log requests are refused for longer.
BACKOFF = (1.0, 3.0, 9.0, 20.0, 40.0, 60.0)
#: Blocks of logs per request.
LOG_RANGE = 10_000
#: Never read past this block, so a later run gives the same file.
LAST_BLOCK = {1: 26_660_000}

#: Seconds between two requests: the archive plan in use refuses faster single calls.
PACE = 0.4


def archive(chain_id: int) -> JsonRpc:
    url = os.environ.get(f"RISKDESK_ARCHIVE_RPC_URL_{chain_id}")
    if not url:
        sys.exit(f"set RISKDESK_ARCHIVE_RPC_URL_{chain_id} to an archive node")
    return JsonRpc(url, timeout=60, min_interval=PACE, backoff=BACKOFF)


def _write(path: Path, read: Callable[[], BaseModel]) -> bool:
    """Write what ``read`` returns to ``path`` unless it is there. False when the read failed."""
    if path.exists():
        return True
    try:
        document = read()
    except (RpcError, LookupError, ValueError) as exc:
        print(f"  skipped {path.name}: {exc}", flush=True)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(document))
    return True


def record(root: Path, chain_id: int, block: int, market_ids: list[str]) -> None:
    reader = morpho_at(archive(chain_id), chain_id, block)
    evm = reader.evm

    def path(kind: str, key: str) -> Path:
        return document_path(root, chain_id, block, kind, key)

    for market_id in market_ids:
        before = evm.requests
        target = path("market", market_id)
        if not _write(target, lambda m=market_id: reader.market(m)):
            continue
        market = json.loads(target.read_text())
        token = market["collateral_token"]["address"] if market.get("collateral_token") else None
        for feed in market["oracle"]["feeds"]:
            address = feed["address"]
            _write(
                path("feed", address),
                lambda a=address: read_feed_history(evm, a, HISTORY_DAYS * DAY),
            )
        if token:
            _write(path("token", token), lambda t=token: ControlReader(evm).token(t))
            _write(path("backing", token), lambda t=token: BackingReader(evm).token(t))
            _write(
                path("supply", token),
                lambda t=token: read_token_supply(evm, t, SUPPLY_HOURS * 3_600),
            )
            _write(path("quote", market_id), lambda m=market_id: read_market_quote(evm, m))
        spent = evm.requests - before
        print(f"{chain_id} @ {block} {market_id[:10]}: {spent} requests", flush=True)


def afterwards(root: Path, chain_id: int, block: int, market_ids: list[str], to_block: int) -> None:
    """Count each market's liquidations and bad debt from the block after ``block``."""
    target = afterwards_path(root, chain_id, block)
    if target.exists():
        return
    reader = morpho_at(archive(chain_id), chain_id, block)
    # The archive plan serves 10,000 blocks of logs per request: one request per range
    # for all the markets at once, then split by market.
    found: dict[str, list[int]] = {market_id: [] for market_id in market_ids}
    topics: list = [LIQUIDATE, market_ids]
    for start in range(block + 1, to_block + 1, LOG_RANGE):
        end = min(start + LOG_RANGE - 1, to_block)
        for log in reader.evm.logs(reader.morpho, topics, start, end):
            # data: repaidAssets, repaidShares, seizedAssets, badDebtAssets, badDebtShares
            bad_debt = int(str(log["data"])[2:][3 * 64 : 4 * 64], 16)
            found[str(log["topics"][1])].append(bad_debt)  # type: ignore[index]
    markets = {
        market_id: MarketAfterwards(
            liquidations=len(bad),
            bad_debt_events=sum(1 for amount in bad if amount),
            bad_debt_assets=str(sum(bad)),
        )
        for market_id, bad in found.items()
    }
    document = Afterwards(
        chain_id=chain_id,
        from_block=block + 1,
        to_block=to_block,
        to_block_time=datetime.fromtimestamp(reader.evm.timestamp_of(to_block), UTC),
        markets=markets,
    )
    target.write_text(document.model_dump_json(indent=2) + "\n")
    print(f"{chain_id} @ {block}: afterwards to block {to_block}", flush=True)


def healthy(cases: Cases, first: int) -> None:
    chain_id, block = cases.healthy.chain_id, cases.healthy.block
    reader = morpho_at(archive(chain_id), chain_id, block)
    ranking = rank_markets(reader.evm, reader.morpho, MorphoApi().listed_markets(chain_id), first)
    print(json.dumps(ranking.top, indent=2))
    print(json.dumps(ranking.summary()), file=sys.stderr)


if __name__ == "__main__":
    loaded = Cases.model_validate_json((HERE / "cases.json").read_text())
    if "--healthy" in sys.argv[1:]:
        healthy(loaded, int(sys.argv[sys.argv.index("--healthy") + 1]))
        sys.exit(0)
    sets = [(i.chain_id, i.block, [m.market_id for m in i.markets]) for i in loaded.incidents]
    sets.append((loaded.healthy.chain_id, loaded.healthy.block, loaded.healthy.markets))
    for chain, block, ids in sets:
        # --reverse lets a second run work from the other end of each list.
        record(HERE, chain, block, ids[::-1] if "--reverse" in sys.argv[1:] else ids)
    # Cases pinned at the same block share a folder, so one file covers all their markets.
    folders: dict[tuple[int, int], list[str]] = {}
    for chain, block, ids in sets:
        folders.setdefault((chain, block), []).extend(ids)
    for (chain, block), ids in folders.items():
        afterwards(HERE, chain, block, ids, min(block + AFTER_BLOCKS, LAST_BLOCK[chain]))
