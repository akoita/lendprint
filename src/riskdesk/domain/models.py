"""Domain values. Amounts are ``Decimal`` in whole token units, prices in quote units."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


@dataclass(frozen=True)
class Position:
    """One borrower's position in one isolated market."""

    subject: str
    collateral: Decimal
    debt: Decimal


@dataclass(frozen=True)
class Market:
    """The parameters of an isolated market that the risk maths needs.

    ``lltv`` is the liquidation loan-to-value as a fraction (0.86 means 86%).
    ``price`` is the collateral price in loan-token units.
    """

    market_id: str
    collateral_symbol: str
    loan_symbol: str
    lltv: Decimal
    price: Decimal


@dataclass(frozen=True)
class PriceReading:
    """A price as a feed reported it, with where it came from."""

    source: str
    answer: Decimal
    updated_at: datetime
    round_id: int


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass(frozen=True)
class Evidence:
    """Where a claim came from: the contract address and the call that was read."""

    address: str
    call: str
    value: str
    block: int | None = None


@dataclass(frozen=True)
class Finding:
    """One explained result of a check."""

    rule: str
    severity: Severity
    subject: str
    message: str
    evidence: tuple[Evidence, ...] = field(default=())
    observed_at: datetime | None = None
