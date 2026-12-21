from decimal import Decimal as D

import pytest

from riskdesk.domain.health import (
    health_factor,
    is_liquidatable,
    liquidation_price,
    max_debt,
    price_drop_to_liquidation,
)
from riskdesk.domain.models import Market, Position

pytestmark = pytest.mark.unit

# 10 WETH at 2,000 USDC, 86% LLTV: up to 17,200 USDC of debt.
MARKET = Market("m", "WETH", "USDC", lltv=D("0.86"), price=D("2000"))


def test_max_debt_is_collateral_value_times_lltv():
    assert max_debt(Position("a", D(10), D(0)), MARKET) == D("17200")


def test_health_factor_is_max_debt_over_debt():
    assert health_factor(Position("a", D(10), D(8600)), MARKET) == D(2)


def test_no_debt_has_no_health_factor():
    assert health_factor(Position("a", D(10), D(0)), MARKET) is None


def test_debt_exactly_at_the_limit_is_not_liquidatable():
    assert not is_liquidatable(Position("a", D(10), D(17200)), MARKET)
    assert is_liquidatable(Position("a", D(10), D("17200.000001")), MARKET)


def test_liquidation_price_and_distance():
    position = Position("a", D(10), D(8600))
    assert liquidation_price(position, MARKET) == D(1000)
    assert price_drop_to_liquidation(position, MARKET) == D("0.5")


def test_already_liquidatable_has_zero_distance():
    assert price_drop_to_liquidation(Position("a", D(1), D(5000)), MARKET) == D(0)


def test_no_collateral_has_no_liquidation_price():
    assert liquidation_price(Position("a", D(0), D(1)), MARKET) is None
