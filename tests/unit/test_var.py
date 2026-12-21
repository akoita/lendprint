import math

import pytest

from riskdesk.domain.var import historical_var, simple_returns

pytestmark = pytest.mark.unit


def test_simple_returns():
    assert simple_returns([100, 110, 99]) == pytest.approx([0.10, -0.10])


def test_returns_reject_non_positive_prices():
    with pytest.raises(ValueError):
        simple_returns([100, 0])


def test_var_is_the_lower_empirical_quantile():
    # 100 returns: -0.10, -0.09, ..., then zeros. At 95%, VaR is the 5th worst loss.
    returns = [-0.10, -0.09, -0.08, -0.07, -0.06] + [0.0] * 95
    var = historical_var(returns, confidence=0.95)
    assert var.value_at_risk == pytest.approx(0.06)
    assert var.expected_shortfall == pytest.approx(0.08)
    assert var.observations == 100


def test_multi_day_var_scales_by_root_time():
    returns = [-0.10, -0.09, -0.08, -0.07, -0.06] + [0.0] * 95
    var = historical_var(returns, confidence=0.95, horizon_days=4)
    assert var.value_at_risk == pytest.approx(0.06 * math.sqrt(4))


@pytest.mark.parametrize("confidence", [0, 1, 1.5])
def test_confidence_must_be_inside_zero_one(confidence):
    with pytest.raises(ValueError):
        historical_var([0.1, -0.1], confidence=confidence)
