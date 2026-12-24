"""The exit check: one true positive and one true negative per rule, and golden files.

Fixtures are the recorded mainnet markets and vaults. Where no recording reaches a stated
limit, the fixture lowers the limit and says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.checks.exit import (
    RULES,
    WAD,
    ExitReport,
    Limits,
    check_exit,
    liquidation_incentive_factor,
)
from riskdesk.schema.market_config import Market, MarketQuote
from tests.snapshots import record_quotes
from tests.snapshots.goldens import (
    documents,
    exit_golden_for,
    quote_for,
    render_exit,
    vaults,
)
from tests.snapshots.record import HERE

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
WBTC_USDC = "1/market-0x3a85e61975115299"  # 90.52% used; Steakhouse USDC supplies 11.23%
# Two recorded vaults lend here; a sale worth 1% of the borrow is 7.80% under the oracle.
CBBTC_USDC = "1/market-0x64d65c9a2d91c36d"
# 100% used; the oracle's scale factor is 10^12 too high, so no sale repays the debt.
PAXG_USDC = "1/market-0x8eaf7b29f02ba8d8"
PT_USD3 = "1/market-0x31574e41d775153b"  # 99.96% used
WSTETH_WETH = "1/market-0xb8fc70e82bc5bb53"  # LLTV 96.5%
# One recorded vault supplies all of it; no Uniswap v3 route sells kBTC for RLUSD.
KBTC_RLUSD = "1/market-0x15bb2a6af0c909ee"
IDLE = "1/market-0xe2ef7a07bb2d2b16"  # no collateral, LLTV 0
STEAKHOUSE = "0xbeef01735c132ada46aa9aa4c54623caa92a64cb"
SENTORA = "0x6dc58a0fdfc8d694e571dc59b9a52eeea780e6bf"


BACKTEST = REPO / "tests" / "snapshots" / "backtest"
# sdeUSD/USDC a week before the November 2025 collapse: an exchange-rate oracle, and a sale
# of 0.1% of the borrow returns 31% of its oracle value against an LLTV of 91.5%.
SDEUSD_USDC = ("1-23665071", "0x0f9563442d64ab3bd3bcb27058db0b0d4046a4c46f0acd811dacae9551d2b129")
# sUSDS/USDT: an exchange-rate oracle, and a route through an empty pool.
SUSDS_USDT = ("1-24852769", "0x3274643db77a064abd3bc851de77556a4ad2e2f502f4f0c80845fa8f909ecf0b")


def stored(case: tuple[str, str]) -> ExitReport:
    """The exit check on a market and its sale quote from the backtest's stored documents."""
    folder, market_id = case
    recorded = Market.model_validate_json(
        (BACKTEST / folder / f"market-{market_id}.json").read_text()
    )
    quoted = MarketQuote.model_validate_json(
        (BACKTEST / folder / f"quote-{market_id}.json").read_text()
    )
    return check_exit(recorded, None, None, quoted)


def path(name: str) -> Path:
    [found] = HERE.glob(f"{name}*.expected.json")
    return found


def market(name: str) -> Market:
    return Market.model_validate_json(path(name).read_text())


def check(
    name: str,
    limits: Limits | None = None,
    with_vaults: bool = True,
    quote: MarketQuote | None | bool = True,
) -> ExitReport:
    """``quote`` True uses the market's recorded sale quote; None checks without one."""
    recorded = market(name)
    quoted = quote_for(recorded) if quote is True else quote or None
    return check_exit(recorded, vaults() if with_vaults else None, limits, quoted)


def quote_path(recorded: Market) -> Path:
    return record_quotes.path_for(recorded.chain_id, recorded.market_id).with_suffix(".quote.json")


def rules(report: ExitReport) -> set[str]:
    return {f.rule for f in report.findings}


def found(report: ExitReport, rule: str):
    [finding] = [f for f in report.findings if f.rule == rule]
    return finding


# rule id -> (true positive, true negative)
FIXTURES: dict[str, tuple[Callable[[], ExitReport], Callable[[], ExitReport]]] = {
    "exit.no_liquidity": (lambda: check(PAXG_USDC), lambda: check(WBTC_USDC)),
    # No recorded market sits between 95% and 99.9%: WBTC/USDC at 90.52% fires at a 90% limit.
    "exit.high_utilization": (
        lambda: check(WBTC_USDC, Limits(high_utilization_bps=9_000)),
        lambda: check(WBTC_USDC),
    ),
    "exit.vault_concentration": (lambda: check(KBTC_RLUSD), lambda: check(WBTC_USDC)),
    "exit.thin_liquidation_incentive": (lambda: check(WSTETH_WETH), lambda: check(WBTC_USDC)),
    "exit.sale_below_debt": (lambda: check(PAXG_USDC), lambda: check(WBTC_USDC)),
    # wstETH/WETH also has an exchange-rate oracle, and its sale returns the oracle value.
    "exit.sale_below_borrow_limit": (lambda: stored(SDEUSD_USDC), lambda: check(WSTETH_WETH)),
    "exit.thin_sale_liquidity": (lambda: check(CBBTC_USDC), lambda: check(WBTC_USDC)),
}


def test_every_rule_has_fixtures():
    assert set(FIXTURES) == {r.id for r in RULES}


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_positive(rule):
    finding = found(FIXTURES[rule][0](), rule)
    assert finding.evidence and "{" not in finding.explanation


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_negative(rule):
    report = FIXTURES[rule][1]()
    assert rule not in rules(report) and report.unevaluated == []


@pytest.mark.parametrize("document", documents(), ids=lambda d: d.parent.name + "/" + d.name[:25])
def test_golden_files_hold_the_reviewed_answers(document):
    assert render_exit(document) == exit_golden_for(document).read_text()


def test_every_recorded_market_has_a_golden_file():
    assert {exit_golden_for(d) for d in documents()} == set(HERE.glob("*/*.exit.json"))


def test_a_fully_used_market_states_what_can_be_withdrawn():
    blocked = found(check(PAXG_USDC), "exit.no_liquidity")
    assert blocked.severity == "high" and blocked.values["utilization"] == "100.00%"
    assert blocked.values["available"].startswith("0 ")
    nearly = check(PT_USD3)
    assert nearly.utilization_bps == 9_996 and "exit.no_liquidity" in rules(nearly)
    assert "exit.high_utilization" not in rules(nearly)  # one finding, the stronger one
    assert int(nearly.available_liquidity) == 18_054_694


def test_utilization_limits_are_inclusive_and_the_report_states_the_numbers():
    report = check(WBTC_USDC)
    assert report.utilization_bps == 9_052 and rules(report) == set()
    assert int(report.available_liquidity) == int(report.total_supply_assets) - int(
        report.total_borrow_assets
    )
    assert "exit.high_utilization" in rules(check(WBTC_USDC, Limits(high_utilization_bps=9_052)))
    assert "exit.high_utilization" not in rules(
        check(WBTC_USDC, Limits(high_utilization_bps=9_053))
    )


def test_each_vault_position_is_listed_largest_first_with_its_share():
    report = check(CBBTC_USDC)
    assert [(p.name, p.kind, p.share_bps) for p in report.positions] == [
        ("Steakhouse USDC", "metamorpho", 1_078),
        ("Steakhouse High Yield USDC", "morpho_vault_v2", 116),
    ]
    assert report.vaults_supplied == 3  # the recorded Ethereum vaults; Base ones are ignored


def test_a_concentrated_vault_is_told_how_much_of_its_position_can_leave():
    report = check(KBTC_RLUSD)
    finding = found(report, "exit.vault_concentration")
    assert finding.subject == SENTORA and finding.values["name"] == "Sentora RLUSD Main"
    assert (finding.values["share"], finding.values["withdrawable"]) == ("100.00%", "9.81%")
    # The vault was recorded later than the market: the finding names the vault's block.
    assert finding.values["vault_block"] == "26669477" != str(report.block)
    assert f"/vault/{SENTORA}" in finding.evidence
    lowered = found(check(WBTC_USDC, Limits(vault_share_bps=1_000)), "exit.vault_concentration")
    assert lowered.subject == STEAKHOUSE and lowered.values["share"] == "11.23%"
    assert lowered.values["withdrawable"] == "84.31%"


def test_without_vault_documents_concentration_is_unevaluated_never_passed():
    report = check(WBTC_USDC, with_vaults=False)
    assert [u.rule for u in report.unevaluated] == ["exit.vault_concentration"]
    assert report.positions == [] and report.vaults_supplied == 0


def test_the_incentive_follows_morphos_formula():
    assert liquidation_incentive_factor(86 * WAD // 100) == 1_043_841_336_116_910_229
    assert liquidation_incentive_factor(WAD // 2) == 115 * 10**16  # capped at 15%
    assert check(WBTC_USDC).liquidation_incentive_bps == 438
    thin = found(check(WSTETH_WETH), "exit.thin_liquidation_incentive")
    assert (thin.values["lltv"], thin.values["incentive"]) == ("96.50%", "1.06%")
    assert "exit.thin_liquidation_incentive" not in rules(
        check(WSTETH_WETH, Limits(min_incentive_bps=106))
    )


def test_an_idle_market_has_no_liquidation_to_judge():
    report = check(IDLE)
    assert report.liquidation_incentive_bps is None and report.utilization_bps == 0
    assert rules(report) == set()


def test_an_unknown_state_is_unevaluated():
    recorded = market(WBTC_USDC)
    unknown = recorded.state.total_borrow_assets.model_copy(
        update={"status": "unknown", "value": None, "reason": "not read"}
    )
    state = recorded.state.model_copy(update={"total_borrow_assets": unknown})
    report = check_exit(
        recorded.model_copy(update={"state": state}), vaults(), quote=quote_for(recorded)
    )
    assert {u.rule for u in report.unevaluated} == {"exit.no_liquidity", "exit.high_utilization"}
    assert report.utilization_bps is None and report.available_liquidity is None


def test_each_quoted_sale_is_judged_against_the_debt_it_repays():
    report = check(WBTC_USDC)
    assert report.quote_block == 26_669_553 != report.block
    assert [(s.size_bps, s.shortfall_bps, s.repays) for s in report.sales] == [
        (10, 18, True),
        (100, 95, True),
        (1_000, 2_618, False),  # above the stated size: reported, not a finding
    ]
    first = report.sales[0]
    # Seizing collateral worth V repays V / 1.0438: the sale must return at least that.
    assert int(first.debt_repaid) == int(first.oracle_value) * WAD // liquidation_incentive_factor(
        86 * WAD // 100
    )
    assert int(first.debt_repaid) <= int(first.amount_out) < int(first.oracle_value)
    assert len(first.pools) == 1 and len(report.sales[1].pools) == 2  # direct, then one hop


def test_a_sale_that_fails_only_at_the_larger_size_is_thin_liquidity():
    thin = found(check(CBBTC_USDC), "exit.thin_sale_liquidity")
    assert thin.severity == "info" and thin.evidence[0] == "/quote/quotes/1"
    assert (thin.values["size"], thin.values["paying"]) == ("1.00%", "0.10%")
    assert (thin.values["shortfall"], thin.values["incentive"]) == ("7.80%", "4.38%")
    assert thin.values["sold"] == "47.5334 cbBTC" and "Uniswap v3" in thin.explanation
    assert "exit.sale_below_debt" not in rules(check(CBBTC_USDC))
    # Judged only up to the stated size: at 0.1% of the borrow the sale repays.
    assert rules(check(CBBTC_USDC, Limits(sale_size_bps=10))) == set()
    # WBTC/USDC fails at 10% of the borrow, and fires once the limit reaches that size.
    wider = found(check(WBTC_USDC, Limits(sale_size_bps=1_000)), "exit.thin_sale_liquidity")
    assert (wider.values["size"], wider.values["paying"]) == ("10.00%", "0.10%")


def test_a_sale_that_fails_at_the_smallest_size_is_below_debt():
    below = found(check(PAXG_USDC), "exit.sale_below_debt")
    assert below.severity == "low" and below.evidence[0] == "/quote/quotes/0"
    assert below.values["size"] == "0.10%" and below.values["shortfall"] == "99.99%"
    assert "exit.thin_sale_liquidity" not in rules(check(PAXG_USDC))


def test_a_sale_with_no_answer_does_not_repay():
    recorded = market(WBTC_USDC)
    quote = quote_for(recorded)
    silent = quote.quotes[0].model_copy(update={"amount_out": None, "route": []})
    report = check_exit(
        recorded, vaults(), quote=quote.model_copy(update={"quotes": [silent, *quote.quotes[1:]]})
    )
    assert report.sales[0].repays is None and report.sales[0].shortfall_bps is None
    assert found(report, "exit.sale_below_debt").values["returned"] == "0 USDC"


def test_without_a_route_or_a_quote_the_sale_rules_are_unevaluated_never_passed():
    sale_rules = [
        "exit.sale_below_debt",
        "exit.sale_below_borrow_limit",
        "exit.thin_sale_liquidity",
    ]
    no_route = check(KBTC_RLUSD)
    assert [u.rule for u in no_route.unevaluated] == sale_rules
    assert "no Uniswap v3 route" in no_route.unevaluated[0].reason
    assert [s.amount_out for s in no_route.sales] == [None, None, None]
    no_quote = check(WBTC_USDC, quote=None)
    assert [u.rule for u in no_quote.unevaluated] == sale_rules
    assert "no sale quote document" in no_quote.unevaluated[0].reason
    assert no_quote.sales == [] and no_quote.quote_block is None
    recorded = market(WBTC_USDC)
    empty = quote_for(recorded).model_copy(update={"quotes": []})
    nothing = check_exit(recorded, vaults(), quote=empty)
    assert [u.rule for u in nothing.unevaluated] == sale_rules
    assert "nothing is borrowed" in nothing.unevaluated[0].reason


def test_a_sale_below_what_the_market_lends_is_high_only_for_an_oracle_off_the_market():
    finding = found(stored(SDEUSD_USDC), "exit.sale_below_borrow_limit")
    assert finding.severity == "high"
    assert "68.82% below" in finding.explanation and "91.50%" in finding.explanation
    assert "an exchange rate" in finding.explanation and "{" not in finding.explanation
    assert finding.evidence[0] == "/quote/quotes/0"
    # PAXG/USDC: no sale repays the debt either, but its feeds follow market prices.
    paxg = check(PAXG_USDC)
    assert "exit.sale_below_debt" in rules(paxg)
    assert "exit.sale_below_borrow_limit" not in rules(paxg)
    assert "exit.sale_below_borrow_limit" not in {u.rule for u in paxg.unevaluated}


def test_an_empty_route_is_not_a_price():
    report = stored(SUSDS_USDT)
    assert "exit.sale_below_borrow_limit" not in rules(report)
    [skipped] = [u for u in report.unevaluated if u.rule == "exit.sale_below_borrow_limit"]
    assert "under 1.00% of the oracle value" in skipped.reason
    # The low rule still says that the sale does not repay the debt.
    assert "exit.sale_below_debt" in rules(report)


def test_a_quote_for_another_market_is_refused():
    with pytest.raises(ValueError, match="the sale quote is for market"):
        check_exit(market(WBTC_USDC), quote=quote_for(market(CBBTC_USDC)))


def test_small_amounts_keep_their_decimals_and_dust_is_given_in_base_units():
    assert found(check(CBBTC_USDC), "exit.thin_sale_liquidity").values["sold"] == "47.5334 cbBTC"
    # The PAXG oracle values a billionth of a token at 8.2M USDC: the amount sold is dust.
    below = found(check(PAXG_USDC), "exit.sale_below_debt")
    assert below.values["sold"] == "1820289114 base units of PAXG"
    assert below.values["returned"] == "6 base units of USDC"


def test_limits_are_the_stated_ones():
    limits = Limits()
    assert (limits.sale_size_bps, limits.empty_route_bps) == (100, 100)
    assert (limits.blocked_bps, limits.high_utilization_bps) == (9_990, 9_500)
    assert (limits.vault_share_bps, limits.min_incentive_bps) == (5_000, 150)


def test_the_rule_catalogue_in_docs_matches_the_code():
    page = (REPO / "docs/features/risk-monitoring/exit-rules.md").read_text()
    documented = set(re.findall(r"`(exit\.[a-z_]+)`", page))
    assert documented == {r.id for r in RULES}
    for rule in RULES:
        assert re.search(rf"`{re.escape(rule.id)}` \| {rule.severity} \|", page), rule.id


def test_cli_exits_by_severity_and_reads_vaults_from_a_scan_directory(capsys, tmp_path):
    scan = tmp_path / "scan" / "1"
    scan.mkdir(parents=True)
    [vault] = HERE.glob("1/vault-0xbeef01735c132ada*.expected.json")
    (scan / f"vault-{STEAKHOUSE}.json").write_text(vault.read_text())
    assert main(["check-exit", str(path(WBTC_USDC))]) == 0
    assert '"vaults_supplied": 0' in capsys.readouterr().out
    assert main(["check-exit", "--vaults", str(tmp_path / "scan"), str(path(WBTC_USDC))]) == 0
    assert '"name": "Steakhouse USDC"' in capsys.readouterr().out
    assert main(["check-exit", str(path(WBTC_USDC)), str(path(PAXG_USDC))]) == 1
    assert main(["check-exit", str(path(WSTETH_WETH))]) == 0  # a low finding
    assert main(["check-exit", "--fail-on", "low", str(path(WSTETH_WETH))]) == 1
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main(["check-exit", str(bad)]) == 3
    (scan / "vault-0xbad.json").write_text("{}")
    assert main(["check-exit", "--vaults", str(tmp_path / "scan"), str(path(WBTC_USDC))]) == 3


def test_cli_reads_the_sale_quote_from_the_quote_cache(capsys, tmp_path):
    recorded = market(CBBTC_USDC)
    cache = tmp_path / "quotes" / "1"
    cache.mkdir(parents=True)
    target = cache / f"quote-{recorded.market_id}.json"
    target.write_text(quote_path(recorded).read_text())
    run = ["check-exit", "--quotes", str(tmp_path / "quotes")]
    assert main([*run, str(path(CBBTC_USDC))]) == 0  # an info finding
    assert '"rule": "exit.thin_sale_liquidity"' in capsys.readouterr().out
    assert main([*run, "--fail-on", "info", str(path(CBBTC_USDC))]) == 1
    # A market with no cached quote is checked without one.
    assert main([*run, str(path(WBTC_USDC))]) == 0
    assert "no sale quote document was supplied" in capsys.readouterr().out
    target.write_text("{}")
    assert main([*run, str(path(CBBTC_USDC))]) == 3


def test_market_quote_command_keeps_a_cached_quote_and_refuses_bad_input(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.delenv("RISKDESK_RPC_URL", raising=False)
    monkeypatch.delenv("RISKDESK_RPC_URL_1", raising=False)
    recorded = market(CBBTC_USDC)
    cache = tmp_path / "quotes"
    (cache / "1").mkdir(parents=True)
    (cache / "1" / f"quote-{recorded.market_id}.json").write_text(quote_path(recorded).read_text())
    # A market already in the cache is not read again: no RPC URL is needed.
    run = ["market-quote", "--chain-id", "1"]
    assert main([*run, "--out", str(cache), "--market", str(path(CBBTC_USDC))]) == 0
    assert "cached at" in capsys.readouterr().err
    assert main([*run, "--out", str(cache), recorded.market_id.upper().replace("0X", "0x")]) == 0
    assert main([*run, "--out", str(cache), "--refresh", recorded.market_id]) == 2  # no RPC URL
    assert main([*run, "--out", str(cache)]) == 3  # nothing named
    assert main([*run, "0x" + "ab" * 32, "0x" + "cd" * 32]) == 3  # two markets need --out
    assert main(["market-quote", "--chain-id", "8453", "--market", str(path(CBBTC_USDC))]) == 3
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main([*run, "--market", str(bad)]) == 3
