"""Checks on a single price reading."""

from __future__ import annotations

from datetime import datetime, timedelta

from riskdesk.domain.models import Evidence, Finding, PriceReading, Severity

RULE_STALE = "feed.stale"
RULE_NON_POSITIVE = "feed.non_positive"


def check_reading(reading: PriceReading, now: datetime, max_age: timedelta) -> list[Finding]:
    """Flag a reading that is older than ``max_age`` or not a positive price."""
    evidence = (
        Evidence(
            address=reading.source,
            call="latestRoundData()",
            value=f"answer={reading.answer} updatedAt={reading.updated_at.isoformat()}",
        ),
    )
    findings: list[Finding] = []
    age = now - reading.updated_at
    if age > max_age:
        findings.append(
            Finding(
                rule=RULE_STALE,
                severity=Severity.HIGH,
                subject=reading.source,
                message=f"Last update {age} ago, over the {max_age} limit",
                evidence=evidence,
                observed_at=now,
            )
        )
    if reading.answer <= 0:
        findings.append(
            Finding(
                rule=RULE_NON_POSITIVE,
                severity=Severity.CRITICAL,
                subject=reading.source,
                message=f"Feed answered {reading.answer}",
                evidence=evidence,
                observed_at=now,
            )
        )
    return findings
