"""The oracle source check: one true positive and one true negative per rule.

Fixtures start from recorded mainnet and Base markets. Where no recorded market shows a
rule firing, the fixture changes the one field the rule reads and says which.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from riskdesk.app.cli import main
from riskdesk.checks.oracle import RULES, Limits, OracleReport, check_oracle
from riskdesk.schema.market_config import Market
from tests.snapshots.goldens import documents, golden_for, render
from tests.snapshots.record import HERE

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

# Recorded markets, by what makes them useful here.
WBTC_USDC = "1/market-0x3a85e61975115299"  # V1, WBTC/BTC * BTC/USD over USDC/USD: clean
CBBTC_USDC = "1/market-0x64d65c9a2d91c36d"  # BTC/USD only: cbBTC = BTC and USDC = USD
USDE_DAI = "1/market-0x8e6aeb10c401de32"  # no feed, no vault
WSTETH_WETH = "1/market-0xb8fc70e82bc5bb53"  # wstETH/stETH exchange rate, nothing else
PAXG_USDC = "1/market-0x8eaf7b29f02ba8d8"  # SCALE_FACTOR 10^36 where 10^24 is due
PT_REUSD = "1/market-0x3db97ef6275e3238"  # Pendle PT oracle; pool far smaller than the borrow
PT_USD3 = "1/market-0x31574e41d775153b"  # Pendle PT oracle; pool far larger than the borrow
PT_MATURED = "1/market-0x37a584c981f6f59f"  # Pendle PT oracle after maturity
CBBTC_USDT = "1/market-0x4fe72543c5c95cd6"  # not a MorphoChainlinkOracle
WETH_USDC_BASE = "8453/market-0x8793cf30"  # WETH = ETH by contract, so no peg finding


def load(name: str) -> Market:
    [path] = HERE.glob(f"{name}*.expected.json")
    return Market.model_validate_json(path.read_text())


def edit(name: str, change: Callable[[dict[str, Any]], None]) -> Market:
    document = load(name).model_dump(mode="json")
    change(document)
    return Market.model_validate(document)


def heartbeat(seconds: int) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        for feed in document["oracle"]["feeds"]:
            feed["heartbeat_seconds"] = {"status": "ok", "value": seconds, "evidence": []}

    return change


def invert_quote(document: dict[str, Any]) -> None:
    feed = document["oracle"]["feeds"][2]
    assert feed["role"] == "quote_feed_1"
    feed["description"]["value"] = "USD / USDC"


def collateral_decimals(n: int) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        document["collateral_token"]["decimals"]["value"] = n

    return change


def rules(report: OracleReport) -> set[str]:
    return {f.rule for f in report.findings}


def unevaluated(report: OracleReport) -> set[str]:
    return {u.rule for u in report.unevaluated}


# rule id -> (true positive, true negative)
FIXTURES: dict[str, tuple[Callable[[], Market], Callable[[], Market]]] = {
    "oracle.fixed_price": (lambda: load(USDE_DAI), lambda: load(WBTC_USDC)),
    "oracle.exchange_rate": (lambda: load(WSTETH_WETH), lambda: load(WBTC_USDC)),
    "oracle.implicit_peg": (lambda: load(CBBTC_USDC), lambda: load(WETH_USDC_BASE)),
    "oracle.pool_liquidity": (lambda: load(PT_REUSD), lambda: load(PT_USD3)),
    "oracle.heartbeat": (
        lambda: edit(WBTC_USDC, heartbeat(86_401)),  # no feed states a heartbeat: set it
        lambda: edit(WBTC_USDC, heartbeat(86_400)),
    ),
    "oracle.scale_mismatch": (lambda: load(PAXG_USDC), lambda: load(WBTC_USDC)),
    "oracle.inverted_feed": (
        lambda: edit(WBTC_USDC, invert_quote),  # the USDC/USD feed described the other way
        lambda: load(WBTC_USDC),
    ),
    "oracle.unknown_source": (lambda: load(CBBTC_USDT), lambda: load(WBTC_USDC)),
}


def test_every_rule_has_fixtures():
    assert set(FIXTURES) == {r.id for r in RULES}


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_positive(rule):
    report = check_oracle(FIXTURES[rule][0]())
    assert rule in rules(report)
    finding = next(f for f in report.findings if f.rule == rule)
    assert finding.evidence and "{" not in finding.explanation


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_negative(rule):
    report = check_oracle(FIXTURES[rule][1]())
    assert rule not in rules(report)
    assert rule not in unevaluated(report)


def pool(**changes: Any) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        document["oracle"]["feeds"][0]["pool"]["value"].update(changes)

    return change


def borrow(amount: int) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        document["state"]["total_borrow_assets"]["value"] = str(amount)

    return change


def test_pool_liquidity_compares_the_pt_reserve_at_the_market_price_with_the_borrow():
    market = load(PT_USD3)
    reserve = int(market.oracle.feeds[0].pool.value.pt_reserve)
    worth = reserve * int(market.oracle.price.value) // 10**36  # in USDT base units
    at_limit = check_oracle(edit(PT_USD3, borrow(worth // 2)))
    assert "oracle.pool_liquidity" not in rules(at_limit)
    [finding] = [
        f
        for f in check_oracle(edit(PT_USD3, borrow(worth // 2 + 1))).findings
        if f.rule == "oracle.pool_liquidity"
    ]
    assert finding.severity == "high"
    assert finding.subject == market.oracle.feeds[0].pool.value.market
    assert finding.values["liquidity"] == f"{worth // 10**6:,} USDT"
    assert "/oracle/feeds/0/pool" in finding.evidence


def test_the_recorded_thin_pool_is_named_with_its_size_and_the_borrow():
    [finding] = [f for f in check_oracle(load(PT_REUSD)).findings if f.rule.endswith("liquidity")]
    assert "less than 2 times the market's borrow" in finding.explanation
    assert finding.values["liquidity"].endswith(" USDC")
    assert finding.values["borrow"].endswith(" USDC")


def test_a_matured_pt_is_not_checked_against_its_pool():
    report = check_oracle(load(PT_MATURED))
    assert "oracle.pool_liquidity" not in rules(report) | unevaluated(report)
    [leg] = [leg for leg in report.legs if leg.category == "pool_price"]
    assert "matured" in leg.reason
    # The same market before maturity, with its real reserve against a huge borrow, fires.
    live = edit(PT_MATURED, lambda d: (pool(expired=False)(d), borrow(10**15)(d)))
    assert "oracle.pool_liquidity" in rules(check_oracle(live))


def test_pool_liquidity_is_not_evaluated_when_the_pool_cannot_be_valued():
    def unread(document: dict[str, Any]) -> None:
        document["oracle"]["feeds"][0]["pool"] = {
            "status": "unknown",
            "reason": "the Pendle market did not answer _storage()",
            "evidence": [],
        }

    not_read = check_oracle(edit(PT_REUSD, unread))
    assert "oracle.pool_liquidity" in unevaluated(not_read)
    assert "oracle.pool_liquidity" not in rules(not_read)
    other_pt = check_oracle(edit(PT_REUSD, pool(pt="0x" + "11" * 20)))
    [skipped] = [u for u in other_pt.unevaluated if u.rule == "oracle.pool_liquidity"]
    assert "not the market's collateral" in skipped.reason
    assert "oracle.pool_liquidity" not in unevaluated(check_oracle(load(WBTC_USDC)))


def test_the_clean_market_has_no_finding_and_nothing_unevaluated():
    report = check_oracle(load(WBTC_USDC))
    assert report.classification == "market_price"
    assert report.findings == []
    assert unevaluated(report) == set()


def test_implicit_pegs_name_the_assets_the_oracle_treats_as_equal():
    pegs = {f.subject for f in check_oracle(load(CBBTC_USDC)).findings}
    assert pegs == {"cbBTC = BTC", "USDC = USD"}
    [steth] = [f for f in check_oracle(load(WSTETH_WETH)).findings if f.rule.endswith("peg")]
    assert steth.subject == "WETH = stETH"


def test_scale_mismatch_states_the_factor():
    [finding] = [f for f in check_oracle(load(PAXG_USDC)).findings]
    assert finding.values["factor"] == "10^12"
    assert finding.values["expected"].startswith("10^24 ")
    wrong = check_oracle(edit(WBTC_USDC, collateral_decimals(18)))
    assert "oracle.scale_mismatch" in rules(wrong)


def update_gaps(*gaps: int) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        for feed in document["oracle"]["feeds"]:
            feed["update_gaps"] = {
                "status": "ok",
                "value": {"gaps_seconds": list(gaps), "max_seconds": max(gaps)},
                "evidence": [],
            }

    return change


def no_update_gaps(document: dict[str, Any]) -> None:
    for feed in document["oracle"]["feeds"]:
        feed["update_gaps"] = {"status": "unknown", "reason": "no history", "evidence": []}


def test_measured_gaps_decide_the_heartbeat_rule_with_an_hour_of_grace():
    # A 24-hour feed lands its update a little late: 86,472 s is normal, not a finding.
    on_time = check_oracle(edit(WBTC_USDC, update_gaps(86_472, 3_600)))
    assert "oracle.heartbeat" not in rules(on_time) | unevaluated(on_time)
    at_limit = check_oracle(edit(WBTC_USDC, update_gaps(90_000)))
    assert "oracle.heartbeat" not in rules(at_limit)
    late = check_oracle(edit(WBTC_USDC, update_gaps(600, 90_001)))
    findings = [f for f in late.findings if f.rule == "oracle.heartbeat"]
    assert len(findings) == len(load(WBTC_USDC).oracle.feeds)
    assert "went, within its last 3 rounds, 90001 seconds" in findings[0].explanation
    assert findings[0].evidence[0].endswith("/update_gaps")


def test_without_a_heartbeat_or_round_history_the_rule_is_unevaluated():
    report = check_oracle(edit(WBTC_USDC, no_update_gaps))
    assert "oracle.heartbeat" in unevaluated(report)
    assert "oracle.heartbeat" not in rules(report)


def test_a_stated_heartbeat_wins_over_measured_gaps():
    def both(document: dict[str, Any]) -> None:
        update_gaps(600)(document)
        heartbeat(86_401)(document)

    assert "oracle.heartbeat" in rules(check_oracle(edit(WBTC_USDC, both)))


def test_the_heartbeat_limit_is_the_stated_one():
    market = edit(WBTC_USDC, heartbeat(3_600))
    assert "oracle.heartbeat" in rules(check_oracle(market, Limits(max_heartbeat_seconds=3_599)))
    assert "oracle.heartbeat" not in rules(check_oracle(market))


USPC_USDC = "1/market-0x2155de91b2bad8b8"  # ERC-4626 collateral: vault leg + NAV feed


def vault_asset(field: str, value: object) -> Callable[[dict[str, Any]], None]:
    def change(document: dict[str, Any]) -> None:
        document["oracle"]["vaults"][0][field]["value"] = value

    return change


def test_a_vault_leg_is_checked_against_its_asset_decimals():
    report = check_oracle(load(USPC_USDC))
    assert report.classification == "composite"
    # Decided, and it passes: 10^(36 + 6 + 8 - 6 - 18) / the 10^6 conversion sample.
    assert "oracle.scale_mismatch" not in rules(report) | unevaluated(report)
    assert [f.rule for f in report.findings] == ["oracle.exchange_rate"] * 2


def test_wrong_vault_asset_decimals_fire_the_scale_rule():
    # Fixture: the recorded vault's asset has 6 decimals; 18 is what a wrong deployment reads.
    report = check_oracle(edit(USPC_USDC, vault_asset("asset_decimals", 18)))
    [finding] = [f for f in report.findings if f.rule == "oracle.scale_mismatch"]
    assert "/oracle/vaults/0/asset_decimals" in finding.evidence
    assert "/oracle/vaults/0/conversion_sample" in finding.evidence
    assert "x 1 / 1000000" in finding.explanation
    assert "off by a factor of 10^12" in finding.explanation


def test_an_unknown_vault_asset_leaves_the_scale_rule_unevaluated():
    def change(document: dict[str, Any]) -> None:
        document["oracle"]["vaults"][0]["asset_decimals"] = {
            "status": "unknown",
            "reason": "asset() did not answer",
            "evidence": [],
        }

    assert "oracle.scale_mismatch" in unevaluated(check_oracle(edit(USPC_USDC, change)))


def test_a_vault_leg_whose_feed_names_no_pair_leaves_pegs_unevaluated_not_passed():
    report = check_oracle(load(USPC_USDC))  # its base feed is described as "USPC NAV"
    assert {"oracle.implicit_peg", "oracle.inverted_feed"} <= unevaluated(report)


def test_the_unit_walk_starts_from_the_vault_asset():
    # Fixture: name the NAV feed's pair. The vault's asset is iUSPC, so a feed quoting
    # USPC / USD leaves iUSPC = USPC unconverted, and USD = USDC is covered by the quote feed.
    def named(document: dict[str, Any]) -> None:
        document["oracle"]["feeds"][0]["description"]["value"] = "USPC / USD NAV"

    report = check_oracle(edit(USPC_USDC, named))
    pegs = [f for f in report.findings if f.rule == "oracle.implicit_peg"]
    assert [f.subject for f in pegs] == ["iUSPC = USPC"]
    assert "/oracle/vaults/0/asset_symbol" in pegs[0].evidence

    def matching(document: dict[str, Any]) -> None:
        named(document)
        document["oracle"]["vaults"][0]["asset_symbol"]["value"] = "USPC"

    assert "oracle.implicit_peg" not in rules(check_oracle(edit(USPC_USDC, matching)))


@pytest.mark.parametrize("document", documents(), ids=lambda p: p.name.split(".")[0])
def test_golden_files_hold_the_reviewed_answers(document):
    assert render(document) == golden_for(document).read_text()


def test_every_recorded_market_has_a_golden_file():
    assert {golden_for(d) for d in documents()} == set(HERE.glob("*/*.oracle.json"))


def test_the_rule_catalogue_in_docs_matches_the_code():
    page = (REPO / "docs/features/risk-monitoring/oracle-rules.md").read_text()
    documented = set(re.findall(r"`(oracle\.[a-z_]+)`", page))
    assert documented == {r.id for r in RULES}
    for rule in RULES:
        assert re.search(rf"`{re.escape(rule.id)}` \| {rule.severity} \|", page), rule.id


def test_the_check_imports_nothing_that_reaches_the_network():
    allowed = {"riskdesk.checks", "riskdesk.schema", "pydantic"}
    offenders = []
    for path in sorted((REPO / "src/riskdesk/checks").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                top = name.split(".")[0]
                if top in sys.stdlib_module_names or top == "__future__":
                    continue
                if not any(name == a or name.startswith(a + ".") for a in allowed):
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []


def test_cli_exit_codes(capsys, tmp_path):
    [clean] = HERE.glob(f"{WBTC_USDC}*.expected.json")
    [unknown] = HERE.glob(f"{CBBTC_USDT}*.expected.json")
    assert main(["check-oracle", str(clean)]) == 0
    assert main(["check-oracle", str(unknown)]) == 0  # info is below the default medium
    assert main(["check-oracle", "--fail-on", "info", str(unknown)]) == 1
    [paxg] = HERE.glob(f"{PAXG_USDC}*.expected.json")
    assert main(["check-oracle", str(clean), str(paxg)]) == 1
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main(["check-oracle", str(bad)]) == 3
    capsys.readouterr()
