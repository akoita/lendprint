"""Read a market or a vault from the chain now, for an agent that is about to act.

The approved reports answer from the block they were read at. An agent about to move
money needs the state of the block it will act in. This module reads that state through
the same readers the reports use, pins it to one block, and says how to read it again:
the command that repeats the read at that block, and how many chain reads a verifier
would make. Reading the same block twice gives the same document.

A live assessment runs every check on documents read now. It is a draft: nobody
approved it, and it says so.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from riskdesk.adapters.evm import Rpc
from riskdesk.app.collect import collect
from riskdesk.app.services import morpho_at
from riskdesk.report import MarketReport, build
from riskdesk.verify import plan

#: What a live answer says about itself, in every result.
LIVE_NOTE = (
    "Read from the chain now, at the block given. Nobody reviewed it. Run `rerun.command` "
    "to read the same block again, and `riskdesk verify` on the saved document to repeat "
    "every chain read it rests on."
)


class NoRpc(LookupError):
    """No RPC URL is configured for the chain."""


@dataclass(frozen=True)
class Reading:
    """One document read from the chain at one block."""

    chain_id: int
    block: int
    kind: str  # "market" or "vault"
    target: str
    document: dict[str, Any]
    requests: int

    def rerun(self) -> dict[str, Any]:
        return {
            "command": f"riskdesk {self.kind} {self.target} --chain-id {self.chain_id} "
            f"--block {self.block}",
            "verify": f"save `{self.kind}` to a file and run `riskdesk verify <file>` "
            "with an archive RPC URL",
            "chain_reads": len(plan({"": self.document}).calls),
        }


@dataclass(frozen=True)
class Assessment:
    """Every check run on one market's documents read at one block. A draft."""

    report: MarketReport
    requests: int

    def rerun(self) -> dict[str, Any]:
        report = self.report
        return {
            "command": f"riskdesk collect {report.market_id} --chain-id {report.chain_id} "
            f"--block {report.block} --out <dir> --report <file>",
            "verify": "run `riskdesk verify <file>` on the report with an archive RPC URL",
        }


class LiveSource:
    """Live reads, one RPC client per chain. ``rpc_for`` returns ``None`` for no URL."""

    def __init__(self, rpc_for: Callable[[int], Rpc | None]) -> None:
        self._rpc_for = rpc_for

    def available(self, chain_id: int) -> bool:
        return self._rpc_for(chain_id) is not None

    def rpc(self, chain_id: int) -> Rpc:
        """The client for ``chain_id``. Raises ``NoRpc`` when none is configured."""
        return self._rpc(chain_id)

    def _rpc(self, chain_id: int) -> Rpc:
        rpc = self._rpc_for(chain_id)
        if rpc is None:
            raise NoRpc(f"no RPC URL is configured for chain {chain_id}")
        return rpc

    def _read(self, kind: str, chain_id: int, target: str, block: int | None) -> Reading:
        reader = morpho_at(self._rpc(chain_id), chain_id, block)
        document = reader.market(target) if kind == "market" else reader.vault(target)
        return Reading(
            chain_id,
            reader.evm.block,
            kind,
            target.lower(),
            document.model_dump(mode="json"),
            reader.evm.requests,
        )

    def market(self, chain_id: int, market_id: str, block: int | None = None) -> Reading:
        return self._read("market", chain_id, market_id, block)

    def vault(self, chain_id: int, vault: str, block: int | None = None) -> Reading:
        return self._read("vault", chain_id, vault, block)

    def assess(
        self, chain_id: int, market_id: str, generated_at: datetime, block: int | None = None
    ) -> Assessment:
        """Read every document of the market and run every check: a draft report."""
        rpc = self._rpc(chain_id)
        with tempfile.TemporaryDirectory(prefix="riskdesk-live-") as tmp:
            done = collect(rpc, chain_id, market_id, Path(tmp), block)
            report = build(Path(tmp), done.market_id, generated_at)
        return Assessment(report, done.requests)
