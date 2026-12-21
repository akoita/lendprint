from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from riskdesk.domain.feeds import RULE_NON_POSITIVE, RULE_STALE, check_reading
from riskdesk.domain.models import PriceReading, Severity

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
FEED = "0x5f4ec3df9cbd43714fe2740f5e3616155c5b8419"


def reading(answer="2000", age=timedelta(minutes=5)):
    return PriceReading(FEED, D(answer), NOW - age, round_id=7)


def test_fresh_positive_reading_has_no_findings():
    assert check_reading(reading(), NOW, timedelta(hours=1)) == []


def test_reading_at_exactly_max_age_is_fresh():
    assert check_reading(reading(age=timedelta(hours=1)), NOW, timedelta(hours=1)) == []


def test_stale_reading_is_high_and_cites_the_call():
    (finding,) = check_reading(reading(age=timedelta(hours=2)), NOW, timedelta(hours=1))
    assert finding.rule == RULE_STALE
    assert finding.severity == Severity.HIGH
    assert finding.subject == FEED
    assert finding.evidence[0].address == FEED
    assert finding.evidence[0].call == "latestRoundData()"


def test_non_positive_answer_is_critical():
    (finding,) = check_reading(reading(answer="0"), NOW, timedelta(hours=1))
    assert finding.rule == RULE_NON_POSITIVE
    assert finding.severity == Severity.CRITICAL
