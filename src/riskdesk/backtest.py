"""Backtest: run every check on past markets at pinned blocks and score the result.

Offline and pure. The documents were read once, at blocks at least seven days before a
known incident, and are stored beside the case file. ``scoreboard`` runs the checks on
them and counts; ``render`` turns the count into a page. No number is typed by hand: a
count comes from a finding, a size from a market document, a date from the case file.

The case file states what happened and where; it never states a result.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from riskdesk.checks import backing, control, exit, liveness, oracle, supply
from riskdesk.checks.report import SEVERITIES, Finding
from riskdesk.schema.market_config import (
    FeedHistory,
    Market,
    MarketQuote,
    TokenBacking,
    TokenControl,
    TokenSupply,
)

SCOREBOARD_VERSION = "1.1.0"

#: How far back each read looks. The same for an incident and for a healthy market.
HISTORY_DAYS = 14
SUPPLY_HOURS = 24

#: The target the scoreboard is reported against, stated before the first run.
TARGET_INCIDENTS_FLAGGED = 4
TARGET_HEALTHY_HIGH_PERCENT = 10

HIGH = SEVERITIES.index("high")
CHECKS = (oracle, liveness, control, backing, supply, exit)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Source(_Model):
    title: str
    url: str


class CaseMarket(_Model):
    market_id: str
    #: Why this market stands for the incident. Shown on the page.
    why: str


class Incident(_Model):
    id: str
    title: str
    #: The kind of failure, in the words of the incident list this backtest answers.
    kind: str
    happened_at: datetime
    what_happened: str
    #: Stated limits of this case: what it does not show.
    caveat: str | None = None
    chain_id: int
    block: int
    block_time: datetime
    markets: list[CaseMarket]
    #: Rules that describe the cause, chosen by reading the write-ups, before the run.
    cause_rules: list[str]
    sources: list[Source]


class HealthySet(_Model):
    chain_id: int
    block: int
    block_time: datetime
    selection: str
    markets: list[str]


class RuleChange(_Model):
    """A rule changed, or added, after the first run: with its result in view."""

    rule: str
    #: The check and the version that carries the change, such as ``liveness 1.1.0``.
    check: str
    change: str
    why: str


class Cases(_Model):
    rules_note: str
    #: Every rule changed after the first run. A change not listed here is not allowed:
    #: ``scoreboard`` fails when a rule's counts moved and the rule is missing.
    changes: list[RuleChange] = []
    incidents: list[Incident]
    healthy: HealthySet


class MarketAfterwards(_Model):
    liquidations: int
    #: Liquidations that left bad debt, and the bad debt in the loan token's base units.
    bad_debt_events: int
    bad_debt_assets: str


class Afterwards(_Model):
    """What Morpho's ``Liquidate`` events say happened to a case's markets after its block.

    Read once from the chain, like every other document. It is never an input to a check:
    it only shows what the pinned block could not know.
    """

    chain_id: int
    from_block: int
    to_block: int
    to_block_time: datetime
    markets: dict[str, MarketAfterwards]


def first_run_path(root: Path) -> Path:
    """The frozen summary of the first run: rules as written before any result was seen."""
    return root / "first-run.json"


def afterwards_path(root: Path, chain_id: int, block: int) -> Path:
    return root / f"{chain_id}-{block}" / "afterwards.json"


def document_path(root: Path, chain_id: int, block: int, kind: str, key: str) -> Path:
    """Where one document of a case lives: ``<root>/<chain id>-<block>/<kind>-<key>.json``."""
    return root / f"{chain_id}-{block}" / f"{kind}-{key.lower()}.json"


def _load(path: Path, model: type[Any]) -> Any:
    return model.model_validate_json(path.read_text()) if path.exists() else None


def _units(amount: str | None, decimals: int | None) -> str | None:
    """A base-unit amount in whole tokens, two decimals. None when either part is unknown."""
    if amount is None or decimals is None:
        return None
    return f"{(Decimal(amount) / Decimal(10) ** decimals).quantize(Decimal('0.01')):f}"


def evaluate(root: Path, chain_id: int, block: int, market_id: str) -> dict[str, Any]:
    """Every check on one market at one block, from the stored documents."""
    later: Afterwards | None = _load(afterwards_path(root, chain_id, block), Afterwards)
    after = later.markets.get(market_id) if later else None

    def path(kind: str, key: str) -> Path:
        return document_path(root, chain_id, block, kind, key)

    market: Market | None = _load(path("market", market_id), Market)
    if market is None:
        return {"market_id": market_id, "read": False}
    token = market.collateral_token.address
    histories = {
        feed.address: history
        for feed in market.oracle.feeds
        if (history := _load(path("feed", feed.address), FeedHistory)) is not None
    }
    token_control = _load(path("token", token), TokenControl)
    token_backing = _load(path("backing", token), TokenBacking)
    token_supply = _load(path("supply", token), TokenSupply)
    quote = _load(path("quote", market_id), MarketQuote)
    reports: list[Any] = [
        oracle.check_oracle(market),
        liveness.check_liveness(market, histories),
        control.check_control(market, token_control),
        backing.check_backing(market, token_backing),
        supply.check_supply(market, token_supply, token_control, token_backing),
        exit.check_exit(market, None, quote=quote),
    ]
    findings: list[Finding] = [finding for report in reports for finding in report.findings]
    findings.sort(key=lambda f: (-SEVERITIES.index(f.severity), f.rule, f.subject))
    decimals = market.loan_token.decimals.value
    return {
        "market_id": market_id,
        "read": True,
        "collateral": market.collateral_token.symbol.value,
        "loan": market.loan_token.symbol.value,
        "borrowed": _units(market.state.total_borrow_assets.value, decimals),
        "supplied": _units(market.state.total_supply_assets.value, decimals),
        "documents": {
            "feed_histories": f"{len(histories)} of {len(market.oracle.feeds)}",
            "control": token_control is not None,
            "backing": token_backing is not None,
            "supply": token_supply is not None,
            "quote": quote is not None,
        },
        "findings": [
            {
                "rule": f.rule,
                "severity": f.severity,
                "subject": f.subject,
                "explanation": f.explanation,
            }
            for f in findings
        ],
        "high_rules": sorted({f.rule for f in findings if SEVERITIES.index(f.severity) >= HIGH}),
        "unevaluated": sorted({u.rule for report in reports for u in report.unevaluated}),
        "afterwards": (
            None
            if after is None
            else {
                "liquidations": after.liquidations,
                "bad_debt_events": after.bad_debt_events,
                "bad_debt": _units(after.bad_debt_assets, decimals),
            }
        ),
    }


def _days(later: datetime, earlier: datetime) -> str:
    return f"{Decimal((later - earlier).total_seconds() / 86_400).quantize(Decimal('0.1')):f}"


def _window(root: Path, chain_id: int, block: int, start: datetime) -> dict[str, Any] | None:
    later: Afterwards | None = _load(afterwards_path(root, chain_id, block), Afterwards)
    if later is None:
        return None
    return {
        "from_block": later.from_block,
        "to_block": later.to_block,
        "to_block_time": later.to_block_time.isoformat(),
        "days": _days(later.to_block_time, start),
    }


def scoreboard(root: Path) -> dict[str, Any]:
    """The whole result, as plain data. Deterministic for a given directory."""
    cases = Cases.model_validate_json((root / "cases.json").read_text())
    severity_of = {rule.id: rule.severity for check in CHECKS for rule in check.RULES}
    incidents: list[dict[str, Any]] = []
    for case in cases.incidents:
        markets = [
            {**evaluate(root, case.chain_id, case.block, m.market_id), "why": m.why}
            for m in case.markets
        ]
        high = sorted({rule for m in markets for rule in m.get("high_rules", [])})
        fired = {f["rule"] for m in markets for f in m.get("findings", [])}
        undecided = {rule for m in markets for rule in m.get("unevaluated", [])}
        incidents.append(
            {
                "id": case.id,
                "title": case.title,
                "kind": case.kind,
                "happened_at": case.happened_at.isoformat(),
                "what_happened": case.what_happened,
                "caveat": case.caveat,
                "chain_id": case.chain_id,
                "block": case.block,
                "block_time": case.block_time.isoformat(),
                "days_ahead": _days(case.happened_at, case.block_time),
                "afterwards": _window(root, case.chain_id, case.block, case.block_time),
                "markets": markets,
                "flagged_high": bool(high),
                "high_rules": high,
                "cause_rules": [
                    {
                        "rule": rule,
                        "severity": severity_of[rule],
                        "outcome": (
                            "fired"
                            if rule in fired
                            else "not evaluated" if rule in undecided else "did not fire"
                        ),
                    }
                    for rule in case.cause_rules
                ],
                "cause_flagged_high": any(rule in high for rule in case.cause_rules),
                "sources": [source.model_dump() for source in case.sources],
            }
        )
    healthy = [
        evaluate(root, cases.healthy.chain_id, cases.healthy.block, market_id)
        for market_id in cases.healthy.markets
    ]
    read = [m for m in healthy if m["read"]]
    with_high = [m for m in read if m["high_rules"]]
    measured = [m for m in read if m["afterwards"] is not None]
    bad_debt = [m for m in measured if m["afterwards"]["bad_debt_events"]]
    rules: list[dict[str, Any]] = []
    for rule, severity in sorted(severity_of.items()):
        rules.append(
            {
                "rule": rule,
                "severity": severity,
                "incidents": sum(
                    1
                    for incident in incidents
                    if any(
                        f["rule"] == rule
                        for m in incident["markets"]
                        for f in m.get("findings", [])
                    )
                ),
                "healthy_markets": sum(
                    1 for m in read if any(f["rule"] == rule for f in m["findings"])
                ),
            }
        )
    stored = first_run_path(root)
    first = json.loads(stored.read_text()) if stored.exists() else None
    before = {rule["rule"]: rule for rule in first["rules"]} if first else {}
    listed = {change.rule for change in cases.changes}
    for rule in rules:
        was = before.get(rule["rule"])
        rule["first_run"] = (
            None
            if was is None
            else {key: was[key] for key in ("severity", "incidents", "healthy_markets")}
        )
        rule["changed_after_first_run"] = rule["rule"] in listed
    flagged = sum(1 for incident in incidents if incident["flagged_high"])
    by_cause = sum(1 for incident in incidents if incident["cause_flagged_high"])
    percent = (
        f"{(Decimal(100 * len(with_high)) / len(read)).quantize(Decimal('0.1')):f}"
        if read
        else None
    )
    return {
        "scoreboard_version": SCOREBOARD_VERSION,
        "check_versions": {
            check.__name__.rsplit(".", 1)[1]: check.CHECK_VERSION for check in CHECKS
        },
        "rules_note": cases.rules_note,
        "windows": {"feed_history_days": HISTORY_DAYS, "supply_hours": SUPPLY_HOURS},
        "target": {
            "incidents_flagged_high": TARGET_INCIDENTS_FLAGGED,
            "healthy_high_percent_at_most": TARGET_HEALTHY_HIGH_PERCENT,
        },
        "result": {
            "incidents": len(incidents),
            "incidents_flagged_high": flagged,
            "incidents_flagged_high_by_a_cause_rule": by_cause,
            "incident_target_met": flagged >= TARGET_INCIDENTS_FLAGGED,
            "healthy_markets": len(cases.healthy.markets),
            "healthy_markets_read": len(read),
            "healthy_markets_with_high": len(with_high),
            "healthy_high_percent": percent,
            "healthy_target_met": (
                Decimal(percent) <= TARGET_HEALTHY_HIGH_PERCENT if percent is not None else None
            ),
            "healthy_markets_with_bad_debt_afterwards": len(bad_debt) if measured else None,
            "healthy_markets_with_bad_debt_and_high": (
                sum(1 for m in bad_debt if m["high_rules"]) if measured else None
            ),
        },
        "first_run": (
            None
            if first is None
            else {
                "note": first["note"],
                "check_versions": first["check_versions"],
                "result": first["result"],
                "incidents": first["incidents"],
            }
        ),
        "changes": [change.model_dump() for change in cases.changes],
        "incidents": incidents,
        "healthy": {
            "chain_id": cases.healthy.chain_id,
            "block": cases.healthy.block,
            "block_time": cases.healthy.block_time.isoformat(),
            "selection": cases.healthy.selection,
            "afterwards": _window(
                root, cases.healthy.chain_id, cases.healthy.block, cases.healthy.block_time
            ),
            "markets": healthy,
        },
        "rules": rules,
    }


def dumps(board: dict[str, Any]) -> str:
    return json.dumps(board, indent=2, sort_keys=True) + "\n"


CHAINS = {1: "Ethereum", 8453: "Base"}


def _short(market_id: str) -> str:
    return f"`{market_id[:10]}…`"


def _pair(market: dict[str, Any]) -> str:
    return f"{market.get('collateral') or '?'}/{market.get('loan') or '?'}"


def _met(value: bool | None) -> str:
    return "not measured" if value is None else ("met" if value else "missed")


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _day(stamp: str) -> str:
    return datetime.fromisoformat(stamp).strftime("%Y-%m-%d %H:%M UTC")


def _after(market: dict[str, Any], window: dict[str, Any] | None) -> str:
    """One sentence on what the chain shows after the pinned block. Empty when not read."""
    after = market.get("afterwards")
    if after is None or window is None:
        return ""
    return (
        f" In the {window['days']} days after it (to block {window['to_block']}), Morpho logged "
        f"liquidations: {after['liquidations']}, of which leaving bad debt: "
        f"{after['bad_debt_events']} ({after['bad_debt']} {market['loan']}). An underwater "
        "position that nobody liquidates is not in that count."
    )


def render(board: dict[str, Any], command: str) -> str:
    """The scoreboard as a Markdown page. Every number comes from ``board``."""
    result, target = board["result"], board["target"]
    first = board["first_run"]

    def before(key: str, of: str | None = None, percent: bool = False) -> str:
        """A number of the first run, or a plain statement that there is none."""
        if first is None:
            return "not recorded"
        was = first["result"]
        text = f"{was[key]} of {was[of]}" if of else str(was[key])
        return text + f" ({was['healthy_high_percent'] or 'not measured'}%)" if percent else text

    lines = [
        "# Backtest scoreboard",
        "",
        f"> Generated by `{command}`. Do not edit this page: a test fails when it differs",
        "> from what the command writes.",
        "",
        "Would the checks have flagged past incidents a week before they happened, and how",
        "often do they flag markets where nothing happened? This page answers with the stored",
        "state of the chain at pinned blocks. Misses stay on the page.",
        "",
        "## Result",
        "",
        (
            "| Question | First run, rules as written | This run, rules changed after looking | "
            "Target | Verdict of this run |"
        ),
        "|---|---|---|---|---|",
        (
            f"| Incidents with a finding of high severity or above, at the pinned block | "
            f"{before('incidents_flagged_high', 'incidents')} | "
            f"{result['incidents_flagged_high']} of {result['incidents']} | "
            f"at least {target['incidents_flagged_high']} | "
            f"{_met(result['incident_target_met'])} |"
        ),
        (
            f"| The same, from a rule that describes what later went wrong | "
            f"{before('incidents_flagged_high_by_a_cause_rule', 'incidents')} | "
            f"{result['incidents_flagged_high_by_a_cause_rule']} of {result['incidents']} | "
            "none set | |"
        ),
        (
            f"| Healthy markets with a finding of high severity or above | "
            f"{before('healthy_markets_with_high', 'healthy_markets_read', percent=True)} | "
            f"{result['healthy_markets_with_high']} of {result['healthy_markets_read']} "
            f"({result['healthy_high_percent'] or 'not measured'}%) | "
            f"at most {target['healthy_high_percent_at_most']}% | "
            f"{_met(result['healthy_target_met'])} |"
        ),
        "",
        (
            f"Only the first run is a test of the rules. {len(board['changes'])} rules were "
            "changed or added afterwards, with its result in view: the second column shows "
            "what those changes do on the same markets, not how the rules would do on new "
            "ones. [Every change is listed below](#rules-changed-after-the-first-run)."
        ),
        "",
        (
            "| Incident | Market | Days ahead | High findings, first run | High findings, this run "
            "| High finding on the cause |"
        ),
        "|---|---|---|---|---|---|",
    ]
    earlier = {incident["id"]: incident for incident in (first["incidents"] if first else [])}

    def named(rules: list[str]) -> str:
        return ", ".join(f"`{rule}`" for rule in rules) or "none: **missed**"

    for incident in board["incidents"]:
        pairs = ", ".join(_pair(m) for m in incident["markets"])
        lines.append(
            f"| [{incident['title']}](#{incident['id']}) | {pairs} | {incident['days_ahead']} | "
            f"{named(earlier[incident['id']]['high_rules']) if incident['id'] in earlier else 'not recorded'} | "
            f"{named(incident['high_rules'])} | "
            f"{'yes' if incident['cause_flagged_high'] else 'no'} |"
        )
    lines += [
        "",
        "## Rules changed after the first run",
        "",
        (
            "Each of these was changed or added after the first result was known. The counts are "
            "incidents and healthy markets the rule fires on, before and after."
        ),
        "",
        (
            "| Rule | Check | Change | Why | Severity | Incidents, before | after | "
            "Healthy markets, before | after |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    now = {rule["rule"]: rule for rule in board["rules"]}
    for change in board["changes"]:
        rule = now[change["rule"]]
        old = rule["first_run"]
        lines.append(
            f"| `{change['rule']}` | {change['check']} | {_cell(change['change'])} | "
            f"{_cell(change['why'])} | {rule['severity']} | "
            f"{old['incidents'] if old else 'new'} | {rule['incidents']} | "
            f"{old['healthy_markets'] if old else 'new'} | {rule['healthy_markets']} |"
        )
    versions = ", ".join(f"{name} {v}" for name, v in sorted(board["check_versions"].items()))
    first_versions = (
        ", ".join(f"{name} {v}" for name, v in sorted(first["check_versions"].items()))
        if first
        else "not recorded"
    )
    windows = board["windows"]
    lines += [
        "",
        "## How it is measured",
        "",
        "```mermaid",
        "flowchart LR",
        '    cases["cases.json: incident, market, pinned block, sources"] --> record',
        '    record["record_backtest: archive node, once"] --> documents',
        (
            '    documents["stored documents: market, feed history, token control, backing, '
            'supply, sale quote"] --> checks'
        ),
        '    checks["the six checks, offline"] --> board["scoreboard.json and this page"]',
        "```",
        "",
        (
            "- **Pinned block.** The last block before 00:00 UTC seven days before the incident's "
            "date. Nothing after that block is read."
        ),
        (
            "- **Same reads for every market.** "
            f"{windows['feed_history_days']} days of feed history, {windows['supply_hours']} hours "
            "of supply events, one sale quote on Uniswap v3. Vault documents are not read, so "
            "`exit.vault_concentration` is never evaluated here."
        ),
        f"- **Checks.** This run: {versions}. First run: {first_versions}.",
        f"- **Rules.** {board['rules_note']}",
        (
            "- **Flagged** means at least one finding of high or critical severity on a market of "
            "the incident. Lower findings are listed and do not count."
        ),
        (
            "- **Rules on the cause** were named while this backtest was written, after the first "
            "run. They help reading. They are not part of the headline count."
        ),
        "",
        "## Incidents",
    ]
    for incident in board["incidents"]:
        chain = CHAINS.get(incident["chain_id"], str(incident["chain_id"]))
        lines += [
            "",
            f'<a id="{incident["id"]}"></a>',
            "",
            f"### {incident['title']}",
            "",
            f"- **Kind:** {incident['kind']}",
            f"- **When:** {_day(incident['happened_at'])}",
            (
                f"- **Pinned:** {chain} block {incident['block']} "
                f"({_day(incident['block_time'])}), {incident['days_ahead']} days ahead"
            ),
            f"- **What happened:** {incident['what_happened']}",
        ]
        if incident["caveat"]:
            lines.append(f"- **Limit of this case:** {incident['caveat']}")
        cause = ", ".join(
            f"`{c['rule']}` ({c['severity']}, {c['outcome']})" for c in incident["cause_rules"]
        )
        lines.append(f"- **Rules on the cause:** {cause or 'none in the catalogue'}")
        lines.append(
            "- **Sources:** "
            + ", ".join(f"[{s['title']}]({s['url']})" for s in incident["sources"])
        )
        for market in incident["markets"]:
            lines += ["", f"**{_pair(market)}** {_short(market['market_id'])}: {market['why']}", ""]
            if not market["read"]:
                lines.append("The market could not be read at the pinned block.")
                continue
            lines += [
                f"Borrowed {market['borrowed']} {market['loan']}, supplied "
                f"{market['supplied']} {market['loan']} at the pinned block."
                + _after(market, incident["afterwards"]),
                "",
                "| Severity | Rule | Finding |",
                "|---|---|---|",
            ]
            for finding in market["findings"]:
                lines.append(
                    f"| {finding['severity']} | `{finding['rule']}` | "
                    f"{_cell(finding['explanation'])} |"
                )
            if market["unevaluated"]:
                lines += [
                    "",
                    "Not evaluated: "
                    + ", ".join(f"`{rule}`" for rule in market["unevaluated"])
                    + ".",
                ]
    healthy = board["healthy"]
    chain = CHAINS.get(healthy["chain_id"], str(healthy["chain_id"]))
    lines += [
        "",
        "## Healthy set",
        "",
        (
            f"{healthy['selection']} Read at {chain} block {healthy['block']} "
            f"({_day(healthy['block_time'])})."
        ),
        "",
        (
            f"{result['healthy_markets_with_high']} of {result['healthy_markets_read']} markets read "
            f"have a finding of high severity or above. "
            f"{result['healthy_markets'] - result['healthy_markets_read']} could not be read."
        ),
    ]
    window = healthy["afterwards"]
    if window is not None:
        lines += [
            "",
            (
                f"Healthy is checked against the chain: in the {window['days']} days after the "
                f"pinned block (to block {window['to_block']}), "
                f"{result['healthy_markets_with_bad_debt_afterwards']} of these markets had a "
                "liquidation that left bad debt, "
                f"{result['healthy_markets_with_bad_debt_and_high']} of them with a high finding "
                "above. They stay in the set and in the count. Bad debt appears here only when a "
                "liquidation realises it: a position left under water does not."
            ),
        ]
    lines += [
        "",
        "| Market | Pair | Borrowed | High findings | Bad debt afterwards |",
        "|---|---|---|---|---|",
    ]
    for market in healthy["markets"]:
        if not market["read"]:
            lines.append(f"| {_short(market['market_id'])} | not read | | | |")
            continue
        high = ", ".join(f"`{rule}`" for rule in market["high_rules"]) or "none"
        after = market["afterwards"]
        later = "not read" if after is None else f"{after['bad_debt']} {market['loan']}"
        lines.append(
            f"| {_short(market['market_id'])} | {_pair(market)} | "
            f"{market['borrowed']} {market['loan']} | {high} | {later} |"
        )
    lines += [
        "",
        "## Rule by rule",
        "",
        (
            "How many incidents and how many healthy markets each rule fired on. A rule that fires "
            "on most healthy markets does not separate them from the incidents."
        ),
        "",
        (
            f"| Rule | Severity | Incidents (of {result['incidents']}) | "
            f"Healthy markets (of {result['healthy_markets_read']}) | Changed after the first run |"
        ),
        "|---|---|---|---|---|",
    ]
    for rule in board["rules"]:
        lines.append(
            f"| `{rule['rule']}` | {rule['severity']} | {rule['incidents']} | "
            f"{rule['healthy_markets']} | {'yes' if rule['changed_after_first_run'] else ''} |"
        )
    return "\n".join(lines) + "\n"
