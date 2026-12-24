"""Read a price feed's recent update history into a ``FeedHistory`` document.

A Chainlink aggregator keeps its past rounds in state, so ``getRoundData`` at one pinned
block returns the whole series: no log scan and no archive node. The reader finds the first
round inside the window by bisection, then reads every round up to the latest in batches.

A feed that serves no round history (a Pyth port, a Pendle oracle) still gets a document:
``rounds`` is ``unknown`` with the reads as evidence, and the latest round and the block
time are enough for the stale-price check.
"""

from __future__ import annotations

import itertools

from riskdesk.adapters.evm import EvmReader, Read
from riskdesk.adapters.morpho import ROUND_MASK, _str, evidence, observed, unknown
from riskdesk.schema.market_config import (
    Evidence,
    FeedHistory,
    LatestRound,
    Observed,
    Round,
)

ROUND = ["uint80", "int256", "uint256", "uint256", "uint80"]
GET_ROUND = "getRoundData(uint80)"
DAY = 86_400
#: The most rounds one document holds. A feed that updates more often is cut to its newest
#: rounds, and the document says so with ``complete: false``.
MAX_ROUNDS = 5_000


def _stamp(read: Read) -> int:
    """``updatedAt`` of a round read, or 0 when the round is not there."""
    return int(str(read.values[3])) if read.values else 0


def read_feed_history(evm: EvmReader, address: str, window_seconds: int = 30 * DAY) -> FeedHistory:
    address = address.lower()
    now = evm.block_timestamp()
    latest = evm.call(address, "latestRoundData()", ROUND)
    rounds, complete, missing = _rounds(evm, address, latest, now - window_seconds)
    return FeedHistory(
        chain_id=evm.chain_id,
        block=evm.block,
        block_timestamp=now,
        feed=address,
        description=observed(evm.call(address, "description()", ["string"]), _str),
        latest_round=observed(
            latest,
            lambda v: LatestRound(
                round_id=str(v[0]),
                answer=str(v[1]),
                started_at=int(str(v[2])),
                updated_at=int(str(v[3])),
                answered_in_round=str(v[4]),
            ),
        ),
        window_seconds=window_seconds,
        complete=complete,
        missing_rounds=missing,
        rounds=rounds,
    )


def _rounds(
    evm: EvmReader, address: str, latest: Read, start: int
) -> tuple[Observed[list[Round]], bool, int]:
    if not latest.values:
        return unknown("latestRoundData() did not answer", latest), False, 0
    latest_id, latest_at = int(str(latest.values[0])), _stamp(latest)
    phase, top = latest_id & ~ROUND_MASK, latest_id & ROUND_MASK
    if top < 2:
        reason = "the latest round is the feed's first: there is no earlier round to read"
        return unknown(reason, latest), False, 0

    probes: list[Read] = [latest]

    def at(number: int) -> int:
        read = evm.call(address, GET_ROUND, ROUND, [phase | number])
        probes.append(read)
        return _stamp(read)

    previous = at(top - 1)
    if previous == 0 or previous >= latest_at:
        reason = (
            "the round before the latest is not readable, or does not carry an earlier "
            "timestamp: getRoundData serves no history here"
        )
        return unknown(reason, *probes), False, 0

    # Bisect for the first round updated at or after ``start``. An unreadable round
    # (timestamp 0) reads as "before the window", which only shortens the series.
    low, high = max(1, top - MAX_ROUNDS + 1), top
    capped = low > 1
    reached_start = False
    if at(low) >= start:
        first = low
    else:
        reached_start = True
        while high - low > 1:
            middle = (low + high) // 2
            if at(middle) >= start:
                high = middle
            else:
                low = middle
        first = high
    complete = reached_start
    reads = evm.calls(address, GET_ROUND, ROUND, [[phase | n] for n in range(first, top)])
    rounds = [
        Round(round_id=str(r.values[0]), answer=str(r.values[1]), updated_at=_stamp(r))
        for r in reads
        if r.values and _stamp(r)
    ]
    missing = len(reads) - len(rounds)
    rounds.append(
        Round(round_id=str(latest_id), answer=str(latest.values[1]), updated_at=latest_at)
    )
    if any(b.updated_at < a.updated_at for a, b in itertools.pairwise(rounds)):
        reason = "round timestamps go backwards: the series is not a usable history"
        return unknown(reason, *probes), False, missing
    why = f"every round id from {phase | first} to {latest_id}, read with {GET_ROUND}"
    if not complete:
        why += (
            f"; the series is cut to the newest {MAX_ROUNDS} rounds"
            if capped
            else "; the feed's current phase starts inside the window"
        )
    cites = [
        Evidence(
            kind="eth_call",
            address=address,
            call=GET_ROUND,
            args=[str(phase | first), str(latest_id)],
        ),
        *(evidence(read) for read in probes),
    ]
    return Observed(status="ok", value=rounds, reason=why, evidence=cites), complete, missing
