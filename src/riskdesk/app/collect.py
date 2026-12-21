"""Read every document a market report needs, in one go.

One market at one block: its configuration, the update history of each feed its oracle
reads, the collateral token's control, backing and supply documents, and a sale quote.
The files land in one directory under the names ``riskdesk report`` reads.

A read that fails stops the collection, and no file is written. Nothing is skipped: a
report built from a partial directory would show the missing checks as unevaluated, and a
reader comparing it with the report before would take that for a change on the chain.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from riskdesk.adapters.evm import Rpc
from riskdesk.adapters.feed_history import DAY, read_feed_history
from riskdesk.adapters.market_quote import read_market_quote
from riskdesk.adapters.token_backing import BackingReader
from riskdesk.adapters.token_control import ControlReader
from riskdesk.adapters.token_supply import read_token_supply
from riskdesk.app.services import morpho_at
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
