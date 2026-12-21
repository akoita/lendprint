"""Price shocks applied to a set of positions in one market."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from riskdesk.domain.health import is_liquidatable
from riskdesk.domain.models import Market, Position


@dataclass(frozen=True)
class ShockResult:
    """What a price shock does to one market."""

    shock: Decimal
    price_after: Decimal
    liquidatable: tuple[str, ...]
    debt_at_risk: Decimal
    bad_debt: Decimal


def apply_shock(market: Market, positions: list[Position], shock: Decimal) -> ShockResult:
    """Move the collateral price by ``shock`` (``-0.3`` is a 30% fall) and report the damage.

    ``bad_debt`` is the debt that seizing all collateral at the shocked price cannot cover,
    before any liquidation incentive, so it is a lower bound.
    """
    if shock <= -1:
        raise ValueError("a shock of -100% or more leaves no price")
    shocked = replace(market, price=market.price * (1 + shock))
    hit = [p for p in positions if is_liquidatable(p, shocked)]
    bad_debt = sum(
        (max(Decimal(0), p.debt - p.collateral * shocked.price) for p in hit), Decimal(0)
    )
    return ShockResult(
        shock=shock,
        price_after=shocked.price,
        liquidatable=tuple(p.subject for p in hit),
        debt_at_risk=sum((p.debt for p in hit), Decimal(0)),
        bad_debt=bad_debt,
    )
