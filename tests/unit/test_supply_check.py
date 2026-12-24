"""The collateral supply check: one true positive and one true negative per rule.

Fixtures are recorded markets and recorded supply, control and backing documents. Where
no recording shows a rule firing at its stated limit, the fixture says what it changes.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.checks.supply import RULES, Limits, SupplyReport, check_supply
from riskdesk.schema.market_config import (
    Market,
    TokenBacking,
    TokenControl,
    TokenSupply,
    dumps,
)
from tests.snapshots.record import HERE as MARKETS
from tests.snapshots.record_tokens import path_for

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
# symbol -> (token, the recorded market that lends against it or serves it)
FIXTURE = {
    "cbBTC": ("0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf", "1/market-0x64d65c9a2d91c36d"),
    "kBTC": ("0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98", "1/market-0x15bb2a6af0c909ee"),
    "PT-USD3": ("0xd59836101ff3b1dfb1da95ba541a68ae3d5fd76e", "1/market-0x31574e41d775153b"),
    # No recorded market lends against these: the wstETH market serves the documents.
    "armUSDTp": ("0xbf29043164660c60a2a72cd15ffe2304e87b6838", "1/market-0xb8fc70e82bc5bb53"),
    "USDT": ("0xdac17f958d2ee523a2206206994597c13d831ec7", "1/market-0xb8fc70e82bc5bb53"),
}
MODELS = {"supply": TokenSupply, "control": TokenControl, "backing": TokenBacking}


def document(symbol: str, what: str):
    path = path_for(1, FIXTURE[symbol][0]).with_suffix(f".{what}.json")
    return MODELS[what].model_validate_json(path.read_text()) if path.exists() else None


def market(symbol: str) -> Market:
    [path] = MARKETS.glob(f"{FIXTURE[symbol][1]}*.expected.json")
    recorded = Market.model_validate_json(path.read_text())
    token = recorded.collateral_token.model_copy(update={"address": FIXTURE[symbol][0]})
    return recorded.model_copy(update={"collateral_token": token})


def check(symbol: str, limits: Limits | None = None, **replace: object) -> SupplyReport:
    """Every document recorded for ``symbol``; ``replace`` swaps one by its name."""
    docs = {what: replace.get(what, document(symbol, what)) for what in MODELS}
    return check_supply(market(symbol), docs["supply"], docs["control"], docs["backing"], limits)


def mirrored(symbol: str) -> TokenSupply:
    """The recorded supply with mints and burns swapped: the same flows, the other way."""
    supply = document(symbol, "supply")
    return supply.model_copy(update={"mints": supply.burns, "burns": supply.mints})


def rules(report: SupplyReport) -> set[str]:
    return {f.rule for f in report.findings}


def unevaluated(report: SupplyReport) -> set[str]:
    return {u.rule for u in report.unevaluated}


def found(report: SupplyReport, rule: str):
    [finding] = [f for f in report.findings if f.rule == rule]
    return finding


# rule id -> (true positive, true negative)
FIXTURES: dict[str, tuple[Callable[[], SupplyReport], Callable[[], SupplyReport]]] = {
    # cbBTC's one recorded mint is 0.19% of supply: it fires at a limit of 0.19%.
    "supply.large_mint": (
        lambda: check("cbBTC", Limits(large_mint_bps=19)),
        lambda: check("cbBTC"),
    ),
    "supply.large_deposit": (lambda: check("armUSDTp"), lambda: check("PT-USD3")),
    "supply.fast_growth": (
        lambda: check("PT-USD3", supply=mirrored("PT-USD3")),
        lambda: check("kBTC"),
    ),
    "supply.fast_shrink": (lambda: check("PT-USD3"), lambda: check("kBTC")),
    "supply.unbounded_mint_authority": (lambda: check("cbBTC"), lambda: check("kBTC")),
}


def test_every_rule_has_fixtures():
    assert set(FIXTURES) == {r.id for r in RULES}


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_positive(rule):
    finding = found(FIXTURES[rule][0](), rule)
    assert finding.evidence and "{" not in finding.explanation
    assert "block 266" in finding.explanation


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_negative(rule):
    report = FIXTURES[rule][1]()
    assert rule not in rules(report) and rule not in unevaluated(report)


def test_the_report_states_what_was_measured_over_the_window():
    report = check("kBTC")
    assert report.findings == [] and report.unevaluated == []
    assert (report.mints, report.burns, report.net_change_bps) == (4, 5, -11)
    assert 86_000 < report.window_seconds < 86_800 and report.largest_mint_bps == 39


def test_a_large_mint_of_a_token_with_nothing_below_it_names_the_transaction():
    report = check("cbBTC", Limits(large_mint_bps=19))
    mint = found(report, "supply.large_mint")
    assert mint.severity == "medium" and mint.values["share"] == "0.19%"
    assert mint.values["transaction"].startswith("0x") and len(mint.values["transaction"]) == 66
    assert "supply.large_deposit" not in rules(report)


def test_a_large_mint_of_a_vault_share_is_a_deposit():
    report = check("armUSDTp")
    deposit = found(report, "supply.large_deposit")
    assert (deposit.severity, deposit.values["share"]) == ("info", "5.78%")
    assert deposit.values["underlying"] == "USDT" and "supply.large_mint" not in rules(report)
    assert "supply.large_deposit" not in rules(check("armUSDTp", Limits(large_mint_bps=579)))


def test_without_the_backing_document_a_large_mint_is_unevaluated_not_guessed():
    report = check("armUSDTp", backing=None)
    assert not rules(report) & {"supply.large_mint", "supply.large_deposit"}
    assert {"supply.large_mint", "supply.large_deposit"} <= unevaluated(report)
    # Under the limit there is nothing to tell apart, so nothing is left open.
    small = check("kBTC", backing=None)
    assert "supply.large_mint" not in unevaluated(small)


def test_net_change_is_signed_and_measured_against_supply_at_the_block():
    shrink = found(check("PT-USD3"), "supply.fast_shrink")
    assert shrink.values["share"] == "11.18%" and shrink.values["limit"] == "10.00%"
    assert check("PT-USD3").net_change_bps == -1118
    grown = check("PT-USD3", supply=mirrored("PT-USD3"))
    assert grown.net_change_bps == 1118 and "supply.fast_shrink" not in rules(grown)
    assert "supply.fast_shrink" not in rules(check("PT-USD3", Limits(net_change_bps=1119)))


def test_a_mint_role_on_a_token_with_nothing_below_it_is_reported_with_its_holder():
    unbounded = found(check("cbBTC"), "supply.unbounded_mint_authority")
    assert "master_minter (0x2b5b99d0096a1ae5641f5041f780a33d004fc1d3)" in unbounded.explanation
    assert unbounded.evidence == ["/control/controllers/2", "/backing/layers/0"]
    # kBTC has an owner but no mint role the reader knows: evaluated, not fired.
    assert "supply.unbounded_mint_authority" not in rules(check("kBTC"))
    for missing in ("control", "backing"):
        report = check("cbBTC", **{missing: None})
        assert "supply.unbounded_mint_authority" in unevaluated(report)


def test_a_token_that_issues_without_transfer_events_shows_no_mints():
    report = check("USDT")
    assert (report.mints, report.burns, report.net_change_bps) == (0, 0, 0)
    assert rules(report) == set()


def test_without_a_supply_document_the_flow_rules_are_unevaluated():
    for supply in (None, document("kBTC", "supply")):  # nothing, or another token's document
        report = check("cbBTC", supply=supply)
        assert report.supply == "not_supplied" and report.mints is None
        assert unevaluated(report) == {r.id for r in RULES} - {"supply.unbounded_mint_authority"}


def test_an_unreadable_total_supply_leaves_the_shares_unevaluated():
    supply = document("kBTC", "supply")
    unknown = supply.total_supply.model_copy(update={"status": "unknown", "value": None})
    report = check("kBTC", supply=supply.model_copy(update={"total_supply": unknown}))
    assert report.findings == [] and report.total_supply is None and report.mints == 4
    assert "supply.fast_growth" in unevaluated(report)


def test_limits_are_the_stated_ones():
    assert (Limits().large_mint_bps, Limits().net_change_bps) == (500, 1_000)


def test_the_rule_catalogue_in_docs_matches_the_code():
    page = (REPO / "docs/features/risk-monitoring/supply-rules.md").read_text()
    documented = set(re.findall(r"`(supply\.[a-z_]+)`", page))
    assert documented == {r.id for r in RULES}
    for rule in RULES:
        assert re.search(rf"`{re.escape(rule.id)}` \| {rule.severity} \|", page), rule.id


def test_cli_reads_the_caches_and_exits_by_severity(capsys, tmp_path):
    for what, prefix in (("supply", "supply"), ("control", "token"), ("backing", "backing")):
        cache = tmp_path / what / "1"
        cache.mkdir(parents=True)
        for symbol in ("cbBTC", "PT-USD3"):
            found_doc = document(symbol, what)
            if found_doc is not None:
                (cache / f"{prefix}-{FIXTURE[symbol][0]}.json").write_text(dumps(found_doc))
    paths = {s: str(next(MARKETS.glob(f"{FIXTURE[s][1]}*.expected.json"))) for s in FIXTURE}
    supplies = ["check-supply", "--supplies", str(tmp_path / "supply")]
    every = [
        *supplies,
        "--controls",
        str(tmp_path / "control"),
        "--backings",
        str(tmp_path / "backing"),
    ]
    assert main([*supplies, paths["cbBTC"]]) == 0
    assert '"rule": "supply.unbounded_mint_authority"' in capsys.readouterr().out  # unevaluated
    assert main([*every, paths["cbBTC"]]) == 0  # a low finding, under the default threshold
    assert main([*every, "--fail-on", "low", paths["cbBTC"]]) == 1
    assert main([*every, "--fail-on", "low", paths["PT-USD3"]]) == 1
    assert main([*every, paths["kBTC"]]) == 0  # not cached
    assert '"supply": "not_supplied"' in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main([*supplies, str(bad)]) == 3
    # token-supply does not touch the network for a token already in the cache.
    offline = ["token-supply", "--chain-id", "1", "--rpc", "http://127.0.0.1:9"]
    assert main([*offline, "--out", str(tmp_path / "supply"), "--market", paths["cbBTC"]]) == 0
    assert "cached" in capsys.readouterr().err
