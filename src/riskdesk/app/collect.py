"""Read every document a market report needs, in one go.

One market at one block: its configuration, the update history of each feed its oracle
reads, the collateral token's control, backing and supply documents, and a sale quote.
The files land in one directory under the names ``riskdesk report`` reads.

A read that fails stops the collection, and no file is written. Nothing is skipped: a
report built from a partial directory would show the missing checks as unevaluated, and a
reader comparing it with the report before would take that for a change on the chain.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from riskdesk.adapters.evm import Rpc
from riskdesk.adapters.feed_history import DAY, read_feed_history
from riskdesk.adapters.jsonrpc import RpcError
from riskdesk.adapters.market_quote import read_market_quote
from riskdesk.adapters.token_backing import BackingReader
from riskdesk.adapters.token_control import ControlReader
from riskdesk.adapters.token_supply import read_token_supply
from riskdesk.app.services import morpho_at
from riskdesk.report import build
from riskdesk.schema.market_config import dumps

#: The windows the published reports use.
HISTORY_DAYS = 14
SUPPLY_HOURS = 24


@dataclass
class Collected:
    chain_id: int
    block: int
    market_id: str
    directory: Path
    requests: int = 0
    files: list[str] = field(default_factory=list)


def collect(
    rpc: Rpc,
    chain_id: int,
    market_id: str,
    directory: Path,
    block: int | None = None,
    history_days: int = HISTORY_DAYS,
    supply_hours: int = SUPPLY_HOURS,
) -> Collected:
    """Write the market's documents into ``directory``.

    Raises on the first read that fails, before any file is written.
    """
    market_id = market_id.lower()
    reader = morpho_at(rpc, chain_id, block)
    evm = reader.evm
    done = Collected(chain_id, evm.block, market_id, directory)
    documents: dict[str, BaseModel] = {}

    def write(name: str, document: BaseModel) -> None:
        documents[name] = document

    market = reader.market(market_id)
    write(f"market-{market_id}.json", market)
    for feed in market.oracle.feeds:
        history = read_feed_history(evm, feed.address, history_days * DAY)
        write(f"feed-{feed.address.lower()}.json", history)
    token = market.collateral_token.address.lower()
    write(f"token-{token}.json", ControlReader(evm).token(token))
    write(f"backing-{token}.json", BackingReader(evm).token(token))
    write(f"supply-{token}.json", read_token_supply(evm, token, supply_hours * 3_600))
    write(f"quote-{market_id}.json", read_market_quote(evm, market_id))
    directory.mkdir(parents=True, exist_ok=True)
    for name, document in documents.items():
        (directory / name).write_text(dumps(document))
        done.files.append(name)
    done.requests = evm.requests
    return done


@dataclass
class Refreshed:
    """What one refresh did: a draft per market read, and the markets it could not read."""

    drafts: list[Path] = field(default_factory=list)
    present: list[Path] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)
    blocks: dict[int, int] = field(default_factory=dict)
    requests: int = 0


def published_markets(reports: Path) -> list[tuple[int, str]]:
    """Every ``(chain id, market id)`` that has a report under ``reports/<chain>/<market>/``."""
    return sorted(
        (int(market.parent.name), market.name)
        for market in reports.glob("*/0x*")
        if market.parent.name.isdigit() and any(market.glob("*.json"))
    )


def refresh(
    rpc_for: Callable[[int], Rpc],
    reports: Path,
    documents: Path,
    generated_at: datetime,
    block: int | None = None,
) -> Refreshed:
    """Read every market under ``reports`` again and write a draft report beside the others.

    The markets of one chain are read at one block: the latest when the run starts, or
    ``block``. A market whose read fails gets no draft and is named in ``failures``; the
    others are still written. A report already stored for that block is never replaced.
    """
    done = Refreshed()
    for chain_id, market_id in published_markets(reports):
        at = done.blocks.get(chain_id, block)
        target_dir = reports / str(chain_id) / market_id
        if at is not None and (target_dir / f"{at}.json").exists():
            done.present.append(target_dir / f"{at}.json")
            continue
        directory = documents / str(chain_id) / market_id
        try:
            read = collect(rpc_for(chain_id), chain_id, market_id, directory, at)
        except (RpcError, LookupError, ValueError) as exc:
            done.failures[f"{chain_id}/{market_id}"] = str(exc)
            continue
        done.blocks.setdefault(chain_id, read.block)
        done.requests += read.requests
        target = target_dir / f"{read.block}.json"
        if target.exists():
            done.present.append(target)
            continue
        target.write_text(dumps(build(directory, market_id, generated_at)))
        done.drafts.append(target)
    return done
