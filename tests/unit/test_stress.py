from decimal import Decimal as D

import pytest

from riskdesk.domain.models import Market, Position
from riskdesk.domain.stress import apply_shock

pytestmark = pytest.mark.unit

MARKET = Market("m", "WETH", "USDC", lltv=D("0.86"), price=D("2000"))
POSITIONS = [
    Position("safe", D(10), D(5000)),  # liquidation price 581.39...
    Position("tight", D(10), D(15000)),  # liquidation price 1744.18...
    Position("deep", D(1), D(1700)),  # liquidation price 1976.74...
]


def test_no_shock_liquidates_nobody():
    result = apply_shock(MARKET, POSITIONS, D(0))
    assert result.liquidatable == ()
    assert result.bad_debt == 0


def test_a_20_percent_fall_hits_the_tight_positions():
    result = apply_shock(MARKET, POSITIONS, D("-0.2"))
    assert result.price_after == D(1600)
    assert result.liquidatable == ("tight", "deep")
    assert result.debt_at_risk == D(16700)
    # deep: 1 WETH worth 1,600 against 1,700 of debt.
    assert result.bad_debt == D(100)


def test_a_total_wipeout_is_rejected():
    with pytest.raises(ValueError):
        apply_shock(MARKET, POSITIONS, D(-1))
