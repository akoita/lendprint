"""The collateral backing check: one true positive and one true negative per rule.

Fixtures are recorded markets and recorded backing documents. Where no recorded market
lends against a token, the fixture serves that token's document as the collateral of a
recorded market and says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.checks.backing import RULES, BackingReport, Limits, check_backing
from riskdesk.schema.market_config import Market, TokenBacking, dumps
from tests.snapshots.record import HERE as MARKETS
from tests.snapshots.record_tokens import path_for

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
# symbol -> (chain id, token, the recorded market that lends against it or serves it)
FIXTURE = {
    "wstETH": (1, "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0", "1/market-0xb8fc70e82bc5bb53"),
    "USPC": (1, "0xbf4e3fbe8b60062a00c7a6b1d97d0d49c2971a19", "1/market-0x2155de91b2bad8b8"),
    "PT-USD3": (1, "0xd59836101ff3b1dfb1da95ba541a68ae3d5fd76e", "1/market-0x31574e41d775153b"),
    "kBTC": (1, "0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98", "1/market-0x15bb2a6af0c909ee"),
    # No recorded market lends against these: the named market serves the document.
    "PT-fxSAVE": (1, "0xc1ea9419dd1dab4dd54aa13b13a766e4de22ebc3", "1/market-0xb8fc70e82bc5bb53"),
    "dCOMP": (1, "0x91d14789071e5e195ffc9f745348736677de3292", "1/market-0xb8fc70e82bc5bb53"),
    "cbETH": (8453, "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22", "8453/market-0x8793cf302b8ffd65"),
    # A MetaMorpho vault share, served as the collateral of a market in its own queue.
    "steakUSDC": (1, "0xbeef01735c132ada46aa9aa4c54623caa92a64cb", "1/market-0x3a85e61975115299"),
}


def backing(symbol: str) -> TokenBacking:
    chain_id, token, _ = FIXTURE[symbol]
    text = path_for(chain_id, token).with_suffix(".backing.json").read_text()
    return TokenBacking.model_validate_json(text)


def market(symbol: str) -> Market:
    """The fixture's market, with the token as its collateral when it lends against another."""
    [path] = MARKETS.glob(f"{FIXTURE[symbol][2]}*.expected.json")
    document = Market.model_validate_json(path.read_text())
    token = document.collateral_token.model_copy(update={"address": FIXTURE[symbol][1]})
    return document.model_copy(update={"collateral_token": token})


def check(symbol: str, limits: Limits | None = None) -> BackingReport:
    return check_backing(market(symbol), backing(symbol), limits)


def looped() -> BackingReport:
    """USPC's document with its chain closed: the walk met USPC again below its asset."""
    document = backing("USPC")
    return check_backing(market("USPC"), document.model_copy(update={"cycle": document.token}))


def rules(report: BackingReport) -> set[str]:
    return {f.rule for f in report.findings}


def found(report: BackingReport, rule: str):
    [finding] = [f for f in report.findings if f.rule == rule]
    return finding


# rule id -> (true positive, true negative)
FIXTURES: dict[str, tuple[Callable[[], BackingReport], Callable[[], BackingReport]]] = {
    "backing.circular": (looped, lambda: check("USPC")),
    "backing.own_market": (lambda: check("steakUSDC"), lambda: check("USPC")),
    "backing.deep_chain": (lambda: check("PT-fxSAVE"), lambda: check("PT-USD3")),
    "backing.bridge_dependency": (lambda: check("kBTC"), lambda: check("wstETH")),
    "backing.rate_unknown": (lambda: check("dCOMP"), lambda: check("wstETH")),
}


def test_every_rule_has_fixtures():
    assert set(FIXTURES) == {r.id for r in RULES}


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_positive(rule):
    report = FIXTURES[rule][0]()
    finding = found(report, rule)
    assert finding.evidence and "{" not in finding.explanation
    assert f"block {report.backing_block}" in finding.explanation


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_negative(rule):
    report = FIXTURES[rule][1]()
    assert rule not in rules(report) and report.unevaluated == []


def test_a_wrapper_and_a_vault_share_with_stated_rates_have_no_finding():
    for symbol, depth in (("wstETH", 1), ("USPC", 1)):
        report = check(symbol)
        assert report.findings == [] and report.unevaluated == []
        assert (report.depth, report.complete) == (depth, True)
        assert report.layers[0].rate is not None


def test_depth_counts_the_layers_below_the_token_against_the_stated_limit():
    at_limit = check("PT-USD3")
    assert at_limit.depth == 3 == Limits().max_depth and "backing.deep_chain" not in rules(at_limit)
    deep = found(check("PT-fxSAVE"), "backing.deep_chain")
    assert (deep.values["depth"], deep.values["limit"]) == ("4", "3")
    assert deep.values["chain"] == (
        "Chain: PT-fxSAVE-29APR2027 -> SY() SY-fxSAVE -> yieldToken() fxSAVE -> asset() fxSP "
        "-> yieldToken() fxUSD"
    )
    assert len(deep.evidence) == 5
    assert "backing.deep_chain" in rules(check("PT-USD3", Limits(max_depth=2)))


def test_a_walk_cut_short_is_deep_when_over_the_limit_and_unevaluated_under_it():
    cut = backing("PT-fxSAVE").model_copy(update={"truncated": True})
    deep = found(check_backing(market("PT-fxSAVE"), cut), "backing.deep_chain")
    assert deep.values["depth"] == "at least 4"
    short = backing("USPC").model_copy(update={"truncated": True})
    report = check_backing(market("USPC"), short)
    assert [u.rule for u in report.unevaluated] == ["backing.deep_chain"]
    assert report.complete is False


def test_a_vault_with_this_market_in_its_queue_backs_the_collateral_with_its_own_loans():
    report = check("steakUSDC")
    own = found(report, "backing.own_market")
    assert own.severity == "high" and own.subject == FIXTURE["steakUSDC"][1]
    assert own.evidence == ["/backing/layers/0/morpho_markets", "/market_id"]
    # The same vault share in a market outside its queue does not fire.
    elsewhere = market("steakUSDC").model_copy(update={"market_id": "0x" + "ab" * 32})
    assert "backing.own_market" not in rules(check_backing(elsewhere, backing("steakUSDC")))


def test_each_bridge_is_named_with_the_contract_the_token_points_to():
    lz = found(check("kBTC"), "backing.bridge_dependency")
    assert "LayerZero endpoint 0x1a44076050125825900e736c501f859c50fe728c" in lz.explanation
    op = found(check("cbETH"), "backing.bridge_dependency")
    assert "OP Stack standard bridge 0x4200000000000000000000000000000000000010" in op.explanation
    assert check("cbETH").chain_id == 8453


def test_a_principal_token_states_no_rate_and_that_is_not_a_finding():
    report = check("PT-USD3")
    assert report.layers[0].kind == "pendle_pt" and report.layers[0].rate is None
    assert "backing.rate_unknown" not in rules(report)
    unknown = found(check("dCOMP"), "backing.rate_unknown")
    assert unknown.values["via"] == "underlying()"


def test_without_the_tokens_own_document_every_rule_is_unevaluated():
    for document in (None, backing("kBTC")):  # nothing, or another token's document
        report = check_backing(market("USPC"), document)
        assert report.findings == [] and report.backing == "not_supplied"
        assert {u.rule for u in report.unevaluated} == {r.id for r in RULES}
    other_chain = backing("USPC").model_copy(update={"chain_id": 8453})
    assert check_backing(market("USPC"), other_chain).backing == "not_supplied"


def test_limits_are_the_stated_ones():
    assert Limits().max_depth == 3


def test_the_rule_catalogue_in_docs_matches_the_code():
    page = (REPO / "docs/features/risk-monitoring/backing-rules.md").read_text()
    documented = set(re.findall(r"`(backing\.[a-z_]+)`", page))
    assert documented == {r.id for r in RULES}
    for rule in RULES:
        assert re.search(rf"`{re.escape(rule.id)}` \| {rule.severity} \|", page), rule.id


def test_cli_reads_the_cache_and_exits_by_severity(capsys, tmp_path):
    cache = tmp_path / "backings" / "1"
    cache.mkdir(parents=True)
    paths = {}
    for symbol in ("USPC", "kBTC"):
        (cache / f"backing-{FIXTURE[symbol][1]}.json").write_text(dumps(backing(symbol)))
        paths[symbol] = str(next(MARKETS.glob(f"{FIXTURE[symbol][2]}*.expected.json")))
    root = str(tmp_path / "backings")
    assert main(["check-backing", "--backings", root, paths["USPC"]]) == 0
    assert main(["check-backing", "--backings", root, paths["kBTC"]]) == 0  # low only
    assert main(["check-backing", "--backings", root, "--fail-on", "low", paths["kBTC"]]) == 1
    capsys.readouterr()
    wsteth = str(next(MARKETS.glob("1/market-0xb8fc70e82bc5bb53*.expected.json")))
    assert main(["check-backing", "--backings", root, wsteth]) == 0  # not cached
    assert '"backing": "not_supplied"' in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main(["check-backing", "--backings", root, str(bad)]) == 3
    # token-backing does not touch the network for a token already in the cache.
    offline = ["token-backing", "--chain-id", "1", "--rpc", "http://127.0.0.1:9", "--out", root]
    assert main([*offline, "--market", paths["kBTC"]]) == 0
    assert "cached" in capsys.readouterr().err
    assert main(["token-backing", "--chain-id", "1"]) == 3  # nothing named
