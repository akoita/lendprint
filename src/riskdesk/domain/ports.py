"""What the domain needs from the outside world. Adapters implement these."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol

from riskdesk.domain.models import Finding, PriceReading


class PriceFeed(Protocol):
    def latest(self, feed: str) -> PriceReading: ...


class FindingStore(Protocol):
    def add(self, finding: Finding) -> int: ...

    def recent(self, limit: int = 50) -> list[Finding]: ...


class Notifier(Protocol):
    def send(self, findings: Iterable[Finding]) -> int: ...


class Clock(Protocol):
    def now(self) -> datetime: ...
