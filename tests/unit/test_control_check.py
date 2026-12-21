"""The collateral control check: one true positive and one true negative per rule.

Fixtures are recorded mainnet markets and recorded control documents. Where no recorded
market lends against a token, the fixture serves that token's document as the collateral of
a recorded market and says so.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from riskdesk.app.cli import main
from riskdesk.checks.control import RULES, ControlReport, Limits, check_control
from riskdesk.schema.market_config import (
    Account,
    Controller,
    Market,
    RoleEvents,
    TokenControl,
    dumps,
)
from tests.snapshots.record import HERE as MARKETS
from tests.snapshots.record_tokens import path_for

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
# Recorded markets, by collateral token.
MARKET = {
    "wstETH": "1/market-0xb8fc70e82bc5bb53",
    "cbBTC": "1/market-0x64d65c9a2d91c36d",
    "kBTC": "1/market-0x15bb2a6af0c909ee",
    "PAXG": "1/market-0x8eaf7b29f02ba8d8",
    "USPC": "1/market-0x2155de91b2bad8b8",
    "WBTC": "1/market-0x3a85e61975115299",
}
TOKEN = {
    "wstETH": "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0",  # no proxy, no role found
    "cbBTC": "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf",  # every role at a codeless address
    "kBTC": "0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98",  # ProxyAdmin owned by one address
    "PAXG": "0x45804880de22913dafe09f4980848ece6ecbaf78",  # 24-hour timelocks
    "USPC": "0xbf4e3fbe8b60062a00c7a6b1d97d0d49c2971a19",  # proxy with an empty admin slot
    "FXRP": "0xce6170ea245dc8d1f275a710a062b70f125f0110",  # 6-of-11 Safe
    "EIGEN": "0xec53bf9167f50cdeb3ae105f56099aaab9061f83",  # 1-of-2 Safe
    "ftUSD": "0xf7d85ec4e7710f71992752eac2111312e73e9c9c",  # 3-of-5 Safe with a module
    "WBTC": "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599",  # owner is an unrecognised contract
}


def market(symbol: str) -> Market:
    [path] = MARKETS.glob(f"{MARKET[symbol]}*.expected.json")
    return Market.model_validate_json(path.read_text())


def control(symbol: str) -> TokenControl:
    text = path_for(1, TOKEN[symbol]).with_suffix(".control.json").read_text()
    return TokenControl.model_validate_json(text)


def check(symbol: str, limits: Limits | None = None) -> ControlReport:
    """The recorded market on ``symbol``; for a token with none, wstETH's market serves it."""
    document = control(symbol)
    if symbol in MARKET:
        return check_control(market(symbol), document, limits)
    base = market("wstETH")
    token = base.collateral_token.model_copy(
        update={"address": document.token, "symbol": document.symbol}
    )
    return check_control(base.model_copy(update={"collateral_token": token}), document, limits)


ROLE_TOKENS = {
    "USR": "0x66a1e37c9b0eaddca17d3662d6c05f4decf3e110",  # a week before its mint
    "ftUSD": TOKEN["ftUSD"],
}


def with_roles(symbol: str) -> ControlReport:
    """The control document read with the token's role events, served to wstETH's market."""
    text = path_for(1, ROLE_TOKENS[symbol]).with_suffix(".roles.json").read_text()
    document = TokenControl.model_validate_json(text)
    base = market("wstETH")
    token = base.collateral_token.model_copy(
        update={"address": document.token, "symbol": document.symbol}
    )
    return check_control(base.model_copy(update={"collateral_token": token}), document)


def rules(report: ControlReport) -> set[str]:
    return {f.rule for f in report.findings}


def unevaluated(report: ControlReport) -> set[str]:
    return {u.rule for u in report.unevaluated}


def found(report: ControlReport, rule: str):
    return [f for f in report.findings if f.rule == rule]


# rule id -> (true positive, true negative)
FIXTURES: dict[str, tuple[Callable[[], ControlReport], Callable[[], ControlReport]]] = {
    "control.single_key_upgrade": (lambda: check("EIGEN"), lambda: check("kBTC")),
    "control.single_key_role": (lambda: check("EIGEN"), lambda: check("cbBTC")),
    "control.unshown_signer_upgrade": (lambda: check("kBTC"), lambda: check("EIGEN")),
    "control.unshown_signer_role": (lambda: check("cbBTC"), lambda: check("PAXG")),
    "control.single_key_on_mint_contract": (lambda: with_roles("USR"), lambda: with_roles("ftUSD")),
    "control.single_key_freeze": (lambda: check("cbBTC"), lambda: check("ftUSD")),
    "control.upgrade_without_delay": (lambda: check("FXRP"), lambda: check("PAXG")),
    "control.safe_module": (lambda: check("ftUSD"), lambda: check("FXRP")),
    "control.unknown_controller": (lambda: check("WBTC"), lambda: check("kBTC")),
}


def test_every_rule_has_fixtures():
    assert set(FIXTURES) == {r.id for r in RULES}


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_positive(rule):
    report = FIXTURES[rule][0]()
    assert rule in rules(report)
    for finding in found(report, rule):
        assert finding.evidence and "{" not in finding.explanation
        assert f"block {report.control_block}" in finding.explanation


@pytest.mark.parametrize("rule", sorted(FIXTURES))
def test_true_negative(rule):
    report = FIXTURES[rule][1]()
    assert rule not in rules(report) and rule not in unevaluated(report)


def test_a_proxy_admin_owned_by_one_address_names_the_whole_path():
    report = check("kBTC")
    [upgrade] = found(report, "control.unshown_signer_upgrade")
    key = "0xe8b1eb881a75543fbe6b250804cdc72adbfaab4d"
    # The chain shows one address, not how many must sign for it: medium, never high.
    assert upgrade.subject == key and upgrade.severity == "medium"
    assert "control.single_key_upgrade" not in rules(report)
    assert (
        "contract 0x836263ae83750cd981aa9594002cd045bea08173, controlled by"
        in upgrade.values["path"]
    )
    assert upgrade.evidence[:2] == [
        "/control/controllers/0/account",
        "/control/controllers/0/account/controlled_by",
    ]
    # An address with no code may be a custody wallet: the finding says what the chain shows.
    assert "custody or MPC wallet" in upgrade.explanation
    admin, owner = report.controllers
    assert (admin.ends_at, admin.ends_at_kind, owner.ends_at) == (key, "eoa", key)


def test_each_single_key_gets_one_finding_naming_its_roles():
    report = check("cbBTC")
    assert [f.values["roles"] for f in found(report, "control.unshown_signer_role")] == [
        "owner",
        "master_minter",
    ]
    assert [f.values["roles"] for f in found(report, "control.single_key_freeze")] == [
        "pauser",
        "blacklister",
    ]
    assert len(found(report, "control.unshown_signer_upgrade")) == 1
    assert not [f for f in report.findings if f.severity in ("high", "critical")]
    # The rescuer role is held by the zero address: nobody, so nothing fires for it.
    assert report.controllers[-1].ends_at_kind == "zero"


def test_a_safe_one_signer_can_move_is_a_single_key_and_the_limit_is_stated():
    report = check("EIGEN")
    [upgrade] = found(report, "control.single_key_upgrade")
    assert "1 of its 2 signers" in upgrade.explanation and upgrade.severity == "high"
    assert "control.single_key_role" in rules(report)
    # FXRP's Safe needs 6 of 11: not a single key, unless the limit is raised to 6.
    assert "control.single_key_upgrade" not in rules(check("FXRP"))
    strict = check("FXRP", Limits(single_key_threshold=6))
    assert "control.single_key_upgrade" in rules(strict)


def test_a_timelock_counts_as_a_delay_only_when_it_delays():
    report = check("PAXG")
    assert report.findings == []
    assert unevaluated(report) == {"control.single_key_on_mint_contract"}
    assert {c.delay_seconds for c in report.controllers} == {86_400}
    document = control("PAXG")
    zeroed = document.controllers[0].account.model_copy(update={"delay_seconds": 0})
    first = document.controllers[0].model_copy(update={"account": zeroed})
    changed = document.model_copy(update={"controllers": [first, *document.controllers[1:]]})
    assert "control.upgrade_without_delay" in rules(check_control(market("PAXG"), changed))


def test_a_module_on_a_controlling_safe_is_reported_once_with_the_roles_it_reaches():
    [module] = found(check("ftUSD"), "control.safe_module")
    assert module.values["count"] == "1" and module.values["threshold"] == "3"
    assert module.values["modules"] == "0xcfbfac74c26f8647cbdb8c5caf80bb5b32e43134"
    assert "minter" in module.values["roles"] and len(module.evidence) == 5


def test_a_token_with_no_role_found_is_unevaluated_never_passed():
    report = check("wstETH")
    assert report.findings == [] and report.controllers == []
    assert unevaluated(report) == {
        "control.single_key_role",
        "control.unshown_signer_role",
        "control.single_key_freeze",
        "control.single_key_on_mint_contract",
    }
    assert report.proxy == "not_detected"


def test_a_proxy_with_an_empty_admin_slot_leaves_the_upgrade_rules_unevaluated():
    report = check("USPC")
    assert {
        "control.single_key_upgrade",
        "control.unshown_signer_upgrade",
        "control.upgrade_without_delay",
    } <= unevaluated(report)
    assert rules(report) == set()
    [admin] = report.controllers
    assert (admin.ends_at_kind, admin.delay_seconds) == ("timelock", 129_600)


def test_a_cut_role_list_leaves_the_role_rule_unevaluated():
    document = control("PAXG").model_copy(update={"incomplete": ["12 members; 10 read"]})
    report = check_control(market("PAXG"), document)
    assert [(cut.rule, cut.reason) for cut in report.unevaluated][:2] == [
        ("control.single_key_role", "12 members; 10 read"),
        ("control.unshown_signer_role", "12 members; 10 read"),
    ]


def test_without_the_tokens_own_document_every_rule_is_unevaluated():
    for document in (None, control("kBTC")):  # nothing, or another token's document
        report = check_control(market("cbBTC"), document)
        assert report.findings == [] and report.control == "not_supplied"
        assert unevaluated(report) == {r.id for r in RULES}
    other_chain = control("cbBTC").model_copy(update={"chain_id": 8453})
    assert check_control(market("cbBTC"), other_chain).control == "not_supplied"


def test_limits_are_the_stated_ones():
    assert (Limits().single_key_threshold, Limits().min_delay_seconds) == (1, 1)


def test_the_rule_catalogue_in_docs_matches_the_code():
    page = (REPO / "docs/features/risk-monitoring/control-rules.md").read_text()
    documented = set(re.findall(r"`(control\.[a-z_]+)`", page))
    assert documented == {r.id for r in RULES}
    for rule in RULES:
        assert re.search(rf"`{re.escape(rule.id)}` \| {rule.severity} \|", page), rule.id


def test_the_check_reads_documents_only():
    tree = ast.parse((REPO / "src/riskdesk/checks/control.py").read_text())
    modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {m for m in modules if m and m.startswith("riskdesk.adapters")}


def test_cli_reads_the_cache_and_exits_by_severity(capsys, tmp_path):
    cache = tmp_path / "controls" / "1"
    cache.mkdir(parents=True)
    for symbol in ("PAXG", "kBTC", "WBTC"):
        (cache / f"token-{TOKEN[symbol]}.json").write_text(dumps(control(symbol)))
    paths = {s: str(next(MARKETS.glob(f"{MARKET[s]}*.expected.json"))) for s in MARKET}
    root = str(tmp_path / "controls")
    assert main(["check-control", "--controls", root, paths["PAXG"]]) == 0
    assert main(["check-control", "--controls", root, paths["WBTC"]]) == 0  # info only
    assert main(["check-control", "--controls", root, "--fail-on", "info", paths["WBTC"]]) == 1
    assert main(["check-control", "--controls", root, paths["PAXG"], paths["kBTC"]]) == 1
    assert main(["check-control", "--controls", root, paths["cbBTC"]]) == 0  # not cached
    assert '"control": "not_supplied"' in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert main(["check-control", "--controls", root, str(bad)]) == 3
    # token-control does not touch the network for a token already in the cache.
    offline = ["token-control", "--chain-id", "1", "--rpc", "http://127.0.0.1:9", "--out", root]
    assert main([*offline, "--market", paths["kBTC"]]) == 0
    assert "cached" in capsys.readouterr().err
    assert main(["token-control", "--chain-id", "1"]) == 3  # nothing named
    assert main(["token-control", "--chain-id", "8453", "--market", paths["kBTC"]]) == 3


# ------------------------------------------------ a key behind a minting contract

MINTING = "0x" + "30" * 20
KEY = "0x" + "e0" * 20


def behind_a_minting_contract(end: Account) -> ControlReport:
    """wstETH's market with a hand-built control document: a contract holds a mint role on
    the token and ``end`` holds a role on that contract."""
    base = control("wstETH")
    minting = Account(address=MINTING, kind="contract", note="owner() did not answer")
    document = base.model_copy(
        update={
            "controllers": [
                Controller(role="SERVICE_ROLE", power="mint", account=minting),
                Controller(role="SERVICE_ROLE", power="other", account=end, on=MINTING),
            ],
            "role_events": [RoleEvents(contract=base.token, from_block=1, events=1, requests=2)],
        }
    )
    return check_control(market("wstETH"), document)


def test_a_key_behind_a_minting_contract_is_medium_and_says_what_is_not_read():
    report = behind_a_minting_contract(Account(address=KEY, kind="eoa"))
    [finding] = found(report, "control.single_key_on_mint_contract")
    assert finding.severity == "medium" and finding.subject == KEY
    assert f"SERVICE_ROLE on {MINTING}" in finding.explanation
    assert "is not read" in finding.explanation
    assert finding.evidence == ["/control/controllers/1/account"]
    # The role is not on the token: the role rules do not count it.
    assert "control.unshown_signer_role" not in rules(report)


def test_a_safe_with_several_signers_behind_a_minting_contract_is_not_reported():
    owners = ["0x" + f"{n:040x}" for n in range(1, 6)]
    safe = Account(address=KEY, kind="safe", threshold=3, owners=owners, modules=[])
    report = behind_a_minting_contract(safe)
    assert "control.single_key_on_mint_contract" not in rules(report) | unevaluated(report)


def test_a_role_on_a_contract_that_cannot_mint_is_not_reported():
    base = control("wstETH")
    holder = Account(address=MINTING, kind="contract")
    document = base.model_copy(
        update={
            "controllers": [
                Controller(role="SERVICE_ROLE", power="other", account=holder),
                Controller(
                    role="SERVICE_ROLE",
                    power="other",
                    account=Account(address=KEY, kind="eoa"),
                    on=MINTING,
                ),
            ],
            "role_events": [],
        }
    )
    report = check_control(market("wstETH"), document)
    assert "control.single_key_on_mint_contract" not in rules(report)


def test_without_the_role_events_the_rule_is_unevaluated_never_passed():
    for symbol in ("cbBTC", "wstETH"):
        report = check(symbol)
        assert "control.single_key_on_mint_contract" in unevaluated(report)
        assert "control.single_key_on_mint_contract" not in rules(report)


def test_usr_a_week_before_its_mint_shows_the_key_behind_four_minting_contracts():
    report = with_roles("USR")
    [finding] = found(report, "control.single_key_on_mint_contract")
    assert finding.subject == "0x15cad41e6bdcadc7121ce65080489c92cf6de398"
    assert finding.explanation.count("SERVICE_ROLE on 0x") == 4
    minters = [c for c in report.controllers if c.power == "mint"]
    assert len(minters) == 5 and {c.role for c in minters} == {"SERVICE_ROLE"}
    # The token's own admin is a 3-of-5 Safe: nothing high.
    assert not [f for f in report.findings if f.severity == "high"]
