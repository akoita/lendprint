"""Historical-simulation value at risk, in the standard library only."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class VaR:
    """Losses as positive fractions of the starting value."""

    confidence: float
    horizon_days: int
    value_at_risk: float
    expected_shortfall: float
    observations: int


def simple_returns(prices: Sequence[float]) -> list[float]:
    """Period-over-period returns. Raises on a non-positive price."""
    if any(p <= 0 for p in prices):
        raise ValueError("prices must be positive")
    return [b / a - 1 for a, b in itertools.pairwise(prices)]


def historical_var(
    returns: Sequence[float], confidence: float = 0.95, horizon_days: int = 1
) -> VaR:
    """VaR and expected shortfall from an empirical return distribution.

    The ``1 - confidence`` quantile uses the lower empirical value (no interpolation).
    Multi-day figures scale by the square root of time, which assumes independent days.
    """
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    if horizon_days < 1:
        raise ValueError("horizon_days must be at least 1")
    if len(returns) < 2:
        raise ValueError("need at least two returns")
    ordered = sorted(returns)
    index = max(0, math.floor((1 - confidence) * len(ordered)) - 1)
    tail = ordered[: index + 1]
    scale = math.sqrt(horizon_days)
    return VaR(
        confidence=confidence,
        horizon_days=horizon_days,
        value_at_risk=max(0.0, -ordered[index]) * scale,
        expected_shortfall=max(0.0, -sum(tail) / len(tail)) * scale,
        observations=len(ordered),
    )
