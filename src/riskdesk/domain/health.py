"""Position health in an isolated market, as Morpho-style markets define it.

A position is healthy while ``debt <= collateral * price * lltv``. The health factor is
``collateral * price * lltv / debt``: below 1 the position can be liquidated.
"""

from __future__ import annotations

from decimal import Decimal

from riskdesk.domain.models import Market, Position

ONE = Decimal(1)


def max_debt(position: Position, market: Market) -> Decimal:
    """The largest debt the position's collateral supports at the market's LLTV."""
    return position.collateral * market.price * market.lltv


def health_factor(position: Position, market: Market) -> Decimal | None:
    """``max_debt / debt``, or ``None`` when the position has no debt."""
    if position.debt <= 0:
        return None
    return max_debt(position, market) / position.debt


def is_liquidatable(position: Position, market: Market) -> bool:
    """True when debt exceeds what the collateral supports."""
    return position.debt > max_debt(position, market)


def liquidation_price(position: Position, market: Market) -> Decimal | None:
    """The collateral price at which the position becomes liquidatable.

    ``None`` when there is no debt, or no collateral to price.
    """
    if position.debt <= 0 or position.collateral <= 0:
        return None
    return position.debt / (position.collateral * market.lltv)


def price_drop_to_liquidation(position: Position, market: Market) -> Decimal | None:
    """The fractional fall in collateral price that makes the position liquidatable.

    0 when it already is; ``None`` when it never can be (no debt or no collateral).
    """
    threshold = liquidation_price(position, market)
    if threshold is None or market.price <= 0:
        return None
    return max(Decimal(0), ONE - threshold / market.price)
