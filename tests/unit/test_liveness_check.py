"""The feed liveness check: one true positive and one true negative per rule.

Fixtures are recorded mainnet markets and recorded feed histories. Where no recording
shows a rule firing, the fixture changes what the rule reads and says how.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.checks.liveness import (
    RULES,
    Limits,
    LivenessReport,
    _weekends,
    check_liveness,
)
from riskdesk.schema.market_config import FeedHistory, Market, dumps
from tests.snapshots.record import HERE as MARKETS
from tests.snapshots.record_feeds import path_for

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
WBTC_USDC = "1/market-0x3a85e61975115299"  # WBTC/BTC, BTC/USD and USDC/USD: all live
PAXG_USDC = "1/market-0x8eaf7b29f02ba8d8"  # two Pyth ports, one of them 202 days stale
CBBTC_USDT = "1/market-0x4fe72543c5c95cd6"  # an oracle the reader does not know

BTC_USD = "0xf4030086522a5beea4988f8ca5b36dbc97bee88c"
WBTC_BTC = "0xfdfd9c85ad200c506cf9e21f1fd8dd01932fbb23"
USDC_USD = "0x8fffffd4afb6115b954bd326cbe7b4ba576818f6"
EUR_USD = "0xb49f677943bc038e9857d61e7d053caa2c1734c1"
PYTH_STALE = "0x7c4561bb0f2d6947beda10f667191f6026e7ac0c"
PYTH_FRESH = "0xc5774412dbd3734a5925936f320ee91a2940488d"
HOUR = 3_600

Change = Callable[[FeedHistory], FeedHistory]


def market(name: str) -> Market:
    [path] = MARKETS.glob(f"{name}*.expected.json")
    return Market.model_validate_json(path.read_text())


def recorded(feed: str) -> FeedHistory:
    return FeedHistory.model_validate_json(
        path_for(1, feed).with_suffix(".history.json").read_text()
    )


def histories(*feeds: str) -> dict[str, FeedHistory]:
    return {feed: recorded(feed) for feed in feeds}


def live(btc: Change | None = None, **other: FeedHistory) -> LivenessReport:
    """WBTC/USDC with its three recorded histories; ``btc`` edits the BTC/USD one."""
    docs = histories(WBTC_BTC, BTC_USD, USDC_USD)
    if btc:
        docs[BTC_USD] = btc(docs[BTC_USD])
    return check_liveness(market(WBTC_USDC), {**docs, **other})


def as_btc(feed: str) -> FeedHistory:
    """Another feed's recorded history, served as if it were the market's BTC/USD feed."""
    return recorded(feed).model_copy(update={"feed": BTC_USD})


def drop(hours: int) -> Change:
    """Remove every round in the ``hours`` before the newest 24 hours: the feed stopped."""

    def change(history: FeedHistory) -> FeedHistory:
        rounds = history.rounds.value
        end = rounds[-1].updated_at - 24 * HOUR
        kept = [r for r in rounds if not end - hours * HOUR < r.updated_at < end]
        return history.model_copy(
            update={"rounds": history.rounds.model_copy(update={"value": kept})}
        )

    return change


def jump(bps: int, after_hours: int) -> Change:
    """Stop the feed for ``after_hours``; its next answer is ``bps`` above the last one."""

    def change(history: FeedHistory) -> FeedHistory:
        stopped = drop(after_hours)(history)
        rounds = list(stopped.rounds.value)
        cut = rounds[-1].updated_at - 24 * HOUR
        i = next(n for n, r in enumerate(rounds) if r.updated_at >= cut)
        before = int(rounds[i - 1].answer)
        after = before + -(-before * bps // 10_000)  # rounded up, so the move is at least bps
        rounds[i] = rounds[i].model_copy(update={"answer": str(after)})
        return stopped.model_copy(
            update={"rounds": stopped.rounds.model_copy(update={"value": rounds})}
        )

    return change


def older(seconds: int) -> Change:
    """Read the same history ``seconds`` later: the block moves on, the feed does not."""
    return lambda h: h.model_copy(update={"block_timestamp": h.block_timestamp + seconds})


def rules(report: LivenessReport) -> set[str]:
    return {f.rule for f in report.findings}


def unevaluated(report: LivenessReport) -> set[str]:
    return {u.rule for u in report.unevaluated}


def finding(report: LivenessReport, rule: str):
    [found] = [f for f in report.findings if f.rule == rule]
    return found


# rule id -> (true positive, true negative)
FIXTURES: dict[str, tuple[Callable[[], LivenessReport], Callable[[], LivenessReport]]] = {
    "liveness.no_staleness_guard": (live, lambda: check_liveness(market(CBBTC_USDT), {})),
    "liveness.stale_price": (
        lambda: check_liveness(market(PAXG_USDC), histories(PYTH_STALE, PYTH_FRESH)),
        live,
    ),
    "liveness.outage": (lambda: live(drop(48)), live),  # the feed frozen for 48 hours
    "liveness.update_gap": (lambda: live(drop(26)), live),
    "liveness.market_hours": (lambda: live(**{BTC_USD: as_btc(EUR_USD)}), live),
    "liveness.jump_after_gap": (lambda: live(jump(200, 21)), lambda: live(jump(199, 21))),
}


def test_every_rule_has_fixtures():
    assert set(FIXTURES) == {r.id for r in RULES}


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_positive(rule):
    report = FIXTURES[rule][0]()
    assert rule in rules(report)
    found = finding(report, rule)
    assert found.evidence and "{" not in found.explanation


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_negative(rule):
    report = FIXTURES[rule][1]()
    assert rule not in rules(report)
    if rule != "liveness.no_staleness_guard":
        assert rule not in unevaluated(report)


def test_the_live_market_has_only_the_missing_guard_and_states_what_was_measured():
    report = live()
    assert rules(report) == {"liveness.no_staleness_guard"} and report.unevaluated == []
    assert report.staleness_guard == "none"
    wbtc, btc, usdc = report.feeds
    assert (wbtc.history, btc.history, usdc.history) == ("read", "read", "read")
    assert btc.rounds > 900 and btc.longest_gap_seconds <= 3_700 and btc.complete
    assert 86_000 < wbtc.longest_gap_seconds < 86_500  # a 24-hour heartbeat, landing late
    assert usdc.age_seconds < 90_000


def test_the_recorded_stale_feed_is_reported_with_its_age_and_block():
    report = check_liveness(market(PAXG_USDC), histories(PYTH_STALE, PYTH_FRESH))
    stale = finding(report, "liveness.stale_price")
    assert stale.severity == "high" and stale.subject == PYTH_STALE
    assert stale.values["age"] == "202.5 days" and stale.values["updated"] == "2026-05-31 16:08"
    assert stale.values["block"] == str(recorded(PYTH_STALE).block)
    # No round history: the gap rules are not evaluated, never passed.
    assert {"liveness.outage", "liveness.update_gap", "liveness.jump_after_gap"} <= unevaluated(
        report
    )
    assert [f.history for f in report.feeds] == ["no_round_history", "no_round_history"]


def test_a_feed_that_states_no_update_time_is_not_called_stale():
    """Exchange-rate adapters answer ``updatedAt = 0``: no time is not an old time."""
    usdc = recorded(USDC_USD)
    latest = usdc.latest_round.value.model_copy(update={"updated_at": 0})
    timeless = usdc.model_copy(
        update={"latest_round": usdc.latest_round.model_copy(update={"value": latest})}
    )
    report = live(**{USDC_USD: timeless})
    assert "liveness.stale_price" not in rules(report)
    [skipped] = [u for u in report.unevaluated if u.rule == "liveness.stale_price"]
    assert "update time of zero" in skipped.reason
    assert skipped.evidence == [f"/history/{USDC_USD}/latest_round"]
    [feed] = [f for f in report.feeds if f.address == USDC_USD]
    assert feed.age_seconds is None


def test_stale_is_measured_against_the_block_time_at_the_stated_limit():
    usdc = recorded(USDC_USD)
    age = usdc.block_timestamp - usdc.latest_round.value.updated_at
    at_limit = live(**{USDC_USD: older(90_000 - age)(usdc)})
    assert "liveness.stale_price" not in rules(at_limit)
    assert "liveness.stale_price" in rules(live(**{USDC_USD: older(90_001 - age)(usdc)}))


def test_a_48_hour_stop_is_an_outage_and_names_the_rounds_and_the_block():
    outage = finding(live(drop(48)), "liveness.outage")
    assert outage.severity == "high"
    assert float(outage.values["gap"].split()[0]) >= 48.0
    assert int(outage.values["to_round"]) > int(outage.values["from_round"])
    assert outage.values["block"] == str(recorded(BTC_USD).block)
    shorter = live(drop(26))
    assert "liveness.outage" not in rules(shorter)
    assert finding(shorter, "liveness.update_gap").values["count"] == "1"


def test_a_daily_feed_is_not_taken_for_a_market_hours_feed():
    # USDC/USD waits 23 hours every day, weekends included: slow, but not a schedule.
    assert "liveness.market_hours" not in rules(live())
    euro = finding(live(**{BTC_USD: as_btc(EUR_USD)}), "liveness.market_hours")
    assert euro.severity == "low" and euro.values["weekends"] == "4"
    assert euro.values["weekend_gap"] == "24.0 hours"


def test_market_hours_needs_two_whole_weekends():
    def last_days(days: int) -> Change:
        def change(history: FeedHistory) -> FeedHistory:
            rounds = history.rounds.value
            kept = [r for r in rounds if r.updated_at >= rounds[-1].updated_at - days * 24 * HOUR]
            return history.model_copy(
                update={"rounds": history.rounds.model_copy(update={"value": kept})}
            )

        return change

    short = live(**{BTC_USD: last_days(6)(as_btc(EUR_USD))})
    assert "liveness.market_hours" not in rules(short)
    assert "liveness.market_hours" in unevaluated(short)
    assert _weekends(0, 7 * 86_400) == [(2 * 86_400, 2 * 86_400 + 45 * HOUR)]  # 1970-01-03


def test_a_feed_without_a_history_document_is_unevaluated_never_passed():
    report = check_liveness(market(WBTC_USDC), histories(WBTC_BTC, USDC_USD))
    missing = [u for u in report.unevaluated if "/oracle/feeds/1" in u.evidence]
    assert {u.rule for u in missing} == {r.id for r in RULES} - {"liveness.no_staleness_guard"}
    assert report.feeds[1].history == "not_supplied" and report.feeds[1].rounds is None
    other_chain = recorded(BTC_USD).model_copy(update={"chain_id": 8453})
    assert (
        check_liveness(market(WBTC_USDC), {BTC_USD: other_chain}).feeds[1].history == "not_supplied"
    )


def test_limits_are_the_stated_ones():
    limits = Limits()
    assert (limits.max_age_seconds, limits.max_gap_seconds) == (90_000, 90_000)
    assert (limits.outage_seconds, limits.jump_bps, limits.min_weekends) == (172_800, 200, 2)
    docs = {**histories(WBTC_BTC, USDC_USD), BTC_USD: drop(26)(recorded(BTC_USD))}
    relaxed = check_liveness(market(WBTC_USDC), docs, Limits(max_gap_seconds=40 * HOUR))
    assert "liveness.update_gap" not in rules(relaxed)


def test_the_rule_catalogue_in_docs_matches_the_code():
    page = (REPO / "docs/features/risk-monitoring/liveness-rules.md").read_text()
    documented = set(re.findall(r"`(liveness\.[a-z_]+)`", page))
    assert documented == {r.id for r in RULES}
    for rule in RULES:
        assert re.search(rf"`{re.escape(rule.id)}` \| {rule.severity} \|", page), rule.id


def test_cli_reads_the_cache_and_exits_by_severity(capsys, tmp_path):
    cache = tmp_path / "histories" / "1"
    cache.mkdir(parents=True)
    for feed in (WBTC_BTC, BTC_USD, USDC_USD, PYTH_STALE, PYTH_FRESH):
        (cache / f"feed-{feed}.json").write_text(dumps(recorded(feed)))
    [clean] = MARKETS.glob(f"{WBTC_USDC}*.expected.json")
    [stale] = MARKETS.glob(f"{PAXG_USDC}*.expected.json")
    root = str(tmp_path / "histories")
    assert main(["check-liveness", "--histories", root, str(clean)]) == 0  # info only
    assert main(["check-liveness", "--histories", root, "--fail-on", "info", str(clean)]) == 1
    assert main(["check-liveness", "--histories", root, str(clean), str(stale)]) == 1
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main(["check-liveness", "--histories", root, str(bad)]) == 3
    # feed-history does not touch the network for a feed already in the cache.
    assert (
        main(
            [
                "feed-history",
                "--chain-id",
                "1",
                "--rpc",
                "http://127.0.0.1:9",
                "--out",
                root,
                BTC_USD,
            ]
        )
        == 0
    )
    assert "cached" in capsys.readouterr().err
