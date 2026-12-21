"""A stress scenario: a small declarative file, identified by its hash."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

BUILT_IN = Path(__file__).resolve().parent / "scenarios"
#: The scenarios a run applies when none is named.
STANDARD = ("price-down-20", "price-down-50", "feed-frozen-48h", "exit-liquidity-cut")


class Scenario(BaseModel):
    """What changes on the fork before the liquidator runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str
    #: Change of the collateral's oracle price, in basis points. -2000 is a 20% fall.
    price_change_bps: int = Field(gt=-10_000, le=0)
    #: Hours the oracle keeps its old price while the true price falls. Nobody can be
    #: liquidated during that time; interest accrues; then the oracle takes the new price.
    feed_frozen_hours: int = Field(default=0, ge=0, le=24 * 30)
    #: Active liquidity left in each Uniswap v3 pool the liquidator can sell through, in
    #: basis points of what the pool holds at the pinned block. 10000 leaves it untouched.
    exit_liquidity_bps: int = Field(default=10_000, gt=0, le=10_000)

    def digest(self) -> str:
        """SHA-256 of the scenario's canonical JSON. Two files with one meaning share it."""
        canonical = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


def load(path: Path) -> Scenario:
    return Scenario.model_validate_json(path.read_text())


def built_in() -> list[Scenario]:
    return [load(path) for path in sorted(BUILT_IN.glob("*.json"))]
