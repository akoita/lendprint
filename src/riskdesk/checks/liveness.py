"""Feed liveness check: can a market's price stop moving while the market stays open?

``check_liveness`` takes a market configuration document and the update history of its
feeds (``FeedHistory`` documents, read once and cached) and returns a report. Pure and
offline: it reads nothing but the documents it is given.

The rules look at when a feed updated, not at where its price comes from; that is the
oracle source check's subject.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks.report import Finding, Rule, Unevaluated, fire
from riskdesk.schema.market_config import Feed, FeedHistory, Market, Round

CHECK_VERSION = "1.1.0"

NO_GUARD = Rule(
    id="liveness.no_staleness_guard",
    severity="info",
    title="No maximum price age",
    template=(
        "The oracle ({kind}) uses each feed's latest answer without checking when it was "
        "updated. If one of its {feeds} feeds stops, the market keeps lending and "
        "liquidating on the last value."
    ),
)
STALE = Rule(
    id="liveness.stale_price",
    severity="high",
    title="Price is stale now",
    template=(
        "{leg} ({description}) last updated at {updated} UTC, {age} before block {block} "
        "({block_time} UTC). The limit is {limit}. The market is using that price."
    ),
)
OUTAGE = Rule(
    id="liveness.outage",
    severity="high",
    title="Feed stopped for two days or more",
    template=(
        "{leg} ({description}) did not update for {gap}, from {start} to {end} UTC (rounds "
        "{from_round} to {to_round}, read at block {block}). The limit is {limit}."
    ),
)
GAP = Rule(
    id="liveness.update_gap",
    severity="medium",
    title="Updates further apart than a day",
    template=(
        "{leg} ({description}) did not update for {gap}, from {start} to {end} UTC (rounds "
        "{from_round} to {to_round}, read at block {block}). The limit is {limit}; {count} "
        "gap(s) passed it in the {covered} read."
    ),
)
MARKET_HOURS = Rule(
    id="liveness.market_hours",
    severity="low",
    title="Feed follows market hours",
    template=(
        "{leg} ({description}) slowed down on each of the {weekends} weekends read: waits of "
        "{weekend_gap} or more between updates, against a median of {weekday_gap} on other "
        "days (read at block {block}). The asset's market closes; this lending market does "
        "not."
    ),
)
JUMP = Rule(
    id="liveness.jump_after_gap",
    severity="medium",
    title="Large move after a quiet period",
    template=(
        "{leg} ({description}) moved {move} in one update after {gap} without one, from "
        "{before} to {after} at {end} UTC (rounds {from_round} to {to_round}, read at block "
        "{block}). Positions were priced at the old value until then."
    ),
)

RULES: tuple[Rule, ...] = (NO_GUARD, STALE, OUTAGE, GAP, MARKET_HOURS, JUMP)

HOUR, DAY = 3_600, 86_400
#: A weekend, for a feed that follows market hours: Saturday 00:00 to Sunday 21:00 UTC.
WEEKEND_SECONDS = 45 * HOUR
KNOWN_UNGUARDED = {"morpho_chainlink_v1", "morpho_chainlink_v2"}


@dataclass(frozen=True)
class Limits:
    """The stated thresholds. Changing one changes which findings fire, so tests pin them."""

    #: A day plus one hour of grace: a feed on a 24-hour heartbeat lands slightly late.
    max_age_seconds: int = 90_000
    max_gap_seconds: int = 90_000
    outage_seconds: int = 2 * DAY
    #: Market hours: every weekend shows a wait this long, and this many times the median.
    weekend_gap_seconds: int = 20 * HOUR
    weekend_ratio: int = 3
    min_weekends: int = 2
    #: A jump: the answer moves this much across a wait at least this long.
    jump_gap_seconds: int = 20 * HOUR
    jump_bps: int = 200


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FeedSummary(_Model):
    """What was measured for one feed. ``None`` means not measured, never zero."""

    source: str
    role: str
    address: str
    description: str | None
    history: Literal["read", "no_round_history", "not_supplied"]
    history_block: int | None
    age_seconds: int | None
    rounds: int | None
    covered_seconds: int | None
    complete: bool | None
    longest_gap_seconds: int | None
    median_gap_seconds: int | None


class LivenessReport(_Model):
    check: Literal["feed_liveness"] = "feed_liveness"
    check_version: Literal["1.1.0"] = "1.1.0"
    chain_id: int
    block: int
    market_id: str
    oracle: str
    staleness_guard: Literal["none", "unknown"]
    feeds: list[FeedSummary]
    findings: list[Finding]
    unevaluated: list[Unevaluated]


def _utc(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%d %H:%M")


def _span(seconds: int) -> str:
    """A duration a person can compare: hours below three days, days above."""
    if seconds < HOUR:
        return f"{seconds // 60} minutes"
    if seconds < 3 * DAY:
        return f"{seconds / HOUR:.1f} hours"
    return f"{seconds / DAY:.1f} days"


def _weekends(first: int, last: int) -> list[tuple[int, int]]:
    """Every Saturday 00:00 to Sunday 21:00 UTC window that lies wholly in ``first..last``."""
    day = first - first % DAY
    # 1970-01-01 was a Thursday, so day number 2 was a Saturday.
    saturday = day + ((2 - day // DAY) % 7) * DAY
    if saturday < first:
        saturday += 7 * DAY
    windows = []
    while saturday + WEEKEND_SECONDS <= last:
        windows.append((saturday, saturday + WEEKEND_SECONDS))
        saturday += 7 * DAY
    return windows


def _market_hours(rounds: list[Round], limits: Limits) -> tuple[int, int, int] | None:
    """(weekends, shortest weekend wait, median other wait) when the pattern holds."""
    windows = _weekends(rounds[0].updated_at, rounds[-1].updated_at)
    if len(windows) < limits.min_weekends:
        return None
    longest = [0] * len(windows)
    other: list[int] = []
    for a, b in zip(rounds, rounds[1:], strict=False):
        gap, on_weekend = b.updated_at - a.updated_at, False
        for i, (start, end) in enumerate(windows):
            if a.updated_at < end and b.updated_at > start:
                longest[i], on_weekend = max(longest[i], gap), True
        if not on_weekend:
            other.append(gap)
    if not other:
        return None
    usual = int(median(other))
    slow = min(longest)
    if slow >= limits.weekend_gap_seconds and slow >= limits.weekend_ratio * usual:
        return len(windows), slow, usual
    return None


def _bps(before: int, after: int) -> int:
    return abs(after - before) * 10_000 // abs(before) if before else 0


def _check_feed(
    index: int, feed: Feed, history: FeedHistory | None, limits: Limits
) -> tuple[FeedSummary, list[Finding], list[Unevaluated]]:
    source = f"/oracle/feeds/{index}"
    description = feed.description.value if feed.description.status == "ok" else None
    leg = f"{feed.role} {feed.address}"
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []
    measured = (STALE, OUTAGE, GAP, MARKET_HOURS, JUMP)

    def summary(**values: object) -> FeedSummary:
        fields: dict[str, object] = {
            "history": "not_supplied",
            "history_block": None,
            "age_seconds": None,
            "rounds": None,
            "covered_seconds": None,
            "complete": None,
            "longest_gap_seconds": None,
            "median_gap_seconds": None,
        }
        return FeedSummary.model_validate(
            {
                "source": source,
                "role": feed.role,
                "address": feed.address,
                "description": description,
                **fields,
                **values,
            }
        )

    if history is None:
        reason = "no update history document was supplied for this feed"
        unevaluated += [Unevaluated(rule=r.id, reason=reason, evidence=[source]) for r in measured]
        return summary(), findings, unevaluated

    doc = f"/history/{feed.address}"
    common = {"leg": leg, "description": description, "block": history.block}
    latest = history.latest_round.value if history.latest_round.status == "ok" else None
    age = None
    if latest is None:
        reason = f"latestRoundData() did not answer: {history.latest_round.reason}"
        unevaluated.append(Unevaluated(rule=STALE.id, reason=reason, evidence=[doc]))
    elif latest.updated_at == 0:
        # Exchange-rate adapters and some PT feeds answer an update time of zero: they
        # compute the price on each call and keep no time. That is no evidence of age.
        reason = "the feed reports an update time of zero: it states no time for its answer"
        unevaluated.append(
            Unevaluated(rule=STALE.id, reason=reason, evidence=[f"{doc}/latest_round"])
        )
    else:
        age = history.block_timestamp - latest.updated_at
        if age > limits.max_age_seconds:
            findings.append(
                fire(
                    STALE,
                    feed.address,
                    [f"{doc}/latest_round", f"{doc}/block_timestamp", source],
                    **common,
                    updated=_utc(latest.updated_at),
                    age=_span(age),
                    block_time=_utc(history.block_timestamp),
                    limit=_span(limits.max_age_seconds),
                )
            )

    rounds = history.rounds.value if history.rounds.status == "ok" else None
    if not rounds or len(rounds) < 2:
        reason = f"the feed serves no round history: {history.rounds.reason}"
        unevaluated += [
            Unevaluated(rule=r.id, reason=reason, evidence=[f"{doc}/rounds"]) for r in measured[1:]
        ]
        return (
            summary(history="no_round_history", history_block=history.block, age_seconds=age),
            findings,
            unevaluated,
        )

    pairs = list(zip(rounds, rounds[1:], strict=False))
    gaps = [b.updated_at - a.updated_at for a, b in pairs]
    covered = rounds[-1].updated_at - rounds[0].updated_at
    widest = max(range(len(gaps)), key=gaps.__getitem__)

    def pair_values(i: int) -> dict[str, object]:
        a, b = pairs[i]
        return {
            "gap": _span(gaps[i]),
            "start": _utc(a.updated_at),
            "end": _utc(b.updated_at),
            "from_round": a.round_id,
            "to_round": b.round_id,
        }

    def pair_evidence(i: int) -> list[str]:
        return [f"{doc}/rounds/value/{i}", f"{doc}/rounds/value/{i + 1}", source]

    if gaps[widest] >= limits.outage_seconds:
        findings.append(
            fire(
                OUTAGE,
                feed.address,
                pair_evidence(widest),
                **common,
                **pair_values(widest),
                limit=_span(limits.outage_seconds),
            )
        )
    elif gaps[widest] > limits.max_gap_seconds:
        findings.append(
            fire(
                GAP,
                feed.address,
                pair_evidence(widest),
                **common,
                **pair_values(widest),
                limit=_span(limits.max_gap_seconds),
                count=sum(1 for g in gaps if g > limits.max_gap_seconds),
                covered=_span(covered),
            )
        )

    pattern = _market_hours(rounds, limits)
    if pattern:
        weekends, weekend_gap, weekday_gap = pattern
        findings.append(
            fire(
                MARKET_HOURS,
                feed.address,
                [f"{doc}/rounds", source],
                **common,
                weekends=weekends,
                weekend_gap=_span(weekend_gap),
                weekday_gap=_span(weekday_gap),
            )
        )
    elif len(_weekends(rounds[0].updated_at, rounds[-1].updated_at)) < limits.min_weekends:
        reason = (
            f"the history read covers {_span(covered)}: fewer than {limits.min_weekends} "
            "whole weekends, too few to tell a schedule from chance"
        )
        unevaluated.append(
            Unevaluated(rule=MARKET_HOURS.id, reason=reason, evidence=[f"{doc}/rounds"])
        )

    jumps = [
        (_bps(int(a.answer), int(b.answer)), i)
        for i, (a, b) in enumerate(pairs)
        if gaps[i] >= limits.jump_gap_seconds
    ]
    if jumps and max(jumps)[0] >= limits.jump_bps:
        bps, i = max(jumps)
        a, b = pairs[i]
        findings.append(
            fire(
                JUMP,
                feed.address,
                pair_evidence(i),
                **common,
                **pair_values(i),
                move=f"{bps / 100:.2f}%",
                before=a.answer,
                after=b.answer,
            )
        )

    return (
        summary(
            history="read",
            history_block=history.block,
            age_seconds=age,
            rounds=len(rounds),
            covered_seconds=covered,
            complete=history.complete,
            longest_gap_seconds=gaps[widest],
            median_gap_seconds=int(median(gaps)),
        ),
        findings,
        unevaluated,
    )


def check_liveness(
    market: Market, histories: dict[str, FeedHistory], limits: Limits | None = None
) -> LivenessReport:
    """Apply every rule in ``RULES`` to each feed of the market's oracle.

    ``histories`` maps a feed address to its history document. A feed with none is reported
    as unevaluated, never as passed.
    """
    limits = limits or Limits()
    oracle = market.oracle
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []
    feeds: list[FeedSummary] = []
    guard: Literal["none", "unknown"] = "unknown"
    if oracle.kind in KNOWN_UNGUARDED:
        guard = "none"
        if oracle.feeds:
            findings.append(
                fire(
                    NO_GUARD,
                    oracle.address,
                    ["/oracle/kind", "/oracle/feeds"],
                    kind=oracle.kind,
                    feeds=len(oracle.feeds),
                )
            )
    else:
        reason = "the oracle is not a MorphoChainlinkOracle V1 or V2: its code is not known"
        unevaluated.append(Unevaluated(rule=NO_GUARD.id, reason=reason, evidence=["/oracle/kind"]))
    for i, feed in enumerate(oracle.feeds):
        history = histories.get(feed.address)
        if history is not None and history.chain_id != market.chain_id:
            history = None
        summary, found, skipped = _check_feed(i, feed, history, limits)
        feeds.append(summary)
        findings += found
        unevaluated += skipped
    return LivenessReport(
        chain_id=market.chain_id,
        block=market.block,
        market_id=market.market_id,
        oracle=oracle.address,
        staleness_guard=guard,
        feeds=feeds,
        findings=findings,
        unevaluated=unevaluated,
    )
