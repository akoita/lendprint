"""The published reports: a static site for people and a JSON tree for programs.

``build_site`` reads report files, keeps only the approved ones, and writes plain HTML and
JSON into a directory any static host can serve. There is no server and no script on the
pages. Every string that came from a chain (a token symbol, a feed description) is
escaped: it is shown as data and can never become markup.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from html import escape
from pathlib import Path
from typing import Any

from riskdesk.checks.report import SEVERITIES
from riskdesk.explanation import render as render_explanation
from riskdesk.report import (
    DISCLAIMER,
    REPORT_VERSION,
    MarketReport,
    ReportFinding,
    json_schema,
    why_not_publishable,
)
from riskdesk.schema.market_config import dumps
from riskdesk.verification import record_for, sentence

API = "api/v1"
CHAINS = {1: "Ethereum", 8453: "Base"}
QUESTIONS = (
    ("price", "Price", "Is the price the market uses right, live and hard to move?"),
    ("control", "Control", "Who can change the collateral, and what backs it?"),
    ("exit", "Exit", "Can lenders leave, and does liquidation repay the debt?"),
)
#: A report whose block is older than this is marked on the index.
STALE_DAYS = 14
VERIFY_PAGE = "docs/features/risk-monitoring/evidence-format.md"

CSS = """
:root{--bg:#fff;--fg:#1a1a1a;--muted:#555;--line:#c9c9c9;--box:#f3f4f6;--link:#0b4fb3;
--critical:#8a0f0f;--high:#a12a00;--medium:#7a5200;--low:#1f5f3a;--info:#234a7d;--none:#3d3d3d}
@media (prefers-color-scheme:dark){:root{--bg:#121416;--fg:#ececec;--muted:#b4b4b4;
--line:#4a4f55;--box:#1e2226;--link:#8ab8ff;--critical:#ff9d9d;--high:#ffb08a;
--medium:#f0c674;--low:#8fd6a8;--info:#a9c7f5;--none:#c8c8c8}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
font:1rem/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
overflow-wrap:break-word}
a{color:var(--link)}a:focus-visible,[tabindex]:focus-visible,summary:focus-visible{
outline:3px solid var(--link);outline-offset:2px}
.skip{position:absolute;left:-999px}.skip:focus{left:.5rem;top:.5rem;background:var(--bg);
padding:.5rem;z-index:1}
header,main,footer{max-width:60rem;margin:0 auto;padding:1rem}
header{border-bottom:1px solid var(--line)}header p{margin:.2rem 0;font-weight:600}
nav ul{list-style:none;display:flex;flex-wrap:wrap;gap:1rem;margin:.3rem 0 0;padding:0}
footer{border-top:1px solid var(--line);color:var(--muted);font-size:.9rem}
h1{font-size:1.7rem;line-height:1.25;margin:.6rem 0}h2{font-size:1.3rem;margin:2rem 0 .5rem}
h3{font-size:1.08rem;margin:1.3rem 0 .3rem}
.notice{background:var(--box);border-left:.3rem solid var(--medium);padding:.7rem 1rem}
.facts{background:var(--box);padding:.7rem 1rem;margin:1rem 0}
.facts dt{font-weight:600}.facts dd{margin:0 0 .5rem}
@media (min-width:40rem){.facts{display:grid;grid-template-columns:12rem 1fr;gap:.2rem 1rem}
.facts dd{margin:0}}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:.5rem 0}
caption{text-align:left;font-weight:600;padding:.3rem 0}
th,td{border:1px solid var(--line);padding:.4rem .6rem;text-align:left;vertical-align:top}
th{background:var(--box)}
code{font:.88rem/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;overflow-wrap:anywhere}
.sev{font-weight:700;white-space:nowrap}.sev-critical{color:var(--critical)}
.sev-high{color:var(--high)}.sev-medium{color:var(--medium)}.sev-low{color:var(--low)}
.sev-info{color:var(--info)}.sev-none{color:var(--none)}
.finding{border:1px solid var(--line);border-left-width:.3rem;padding:.6rem 1rem;margin:.7rem 0}
.finding h3{margin-top:0}.finding ul{margin:.3rem 0;padding-left:1.2rem}
details{margin:.6rem 0}summary{cursor:pointer;font-weight:600}.muted{color:var(--muted)}
"""


@dataclass
class Built:
    """What ``build_site`` wrote and what it left out."""

    out: Path
    markets: int = 0
    reports: int = 0
    pages: list[str] = field(default_factory=list)
    json_files: list[str] = field(default_factory=list)
    #: Report file -> why it was not published.
    skipped: dict[str, str] = field(default_factory=dict)


def _e(value: object) -> str:
    return escape("" if value is None else str(value), quote=True)


def _chain(chain_id: int) -> str:
    return CHAINS.get(chain_id, f"chain {chain_id}")


def _when(instant: datetime) -> str:
    return instant.strftime("%Y-%m-%d %H:%M UTC")


def block_time(report: MarketReport) -> datetime | None:
    """When the report's block was mined, from a document read at that block.

    The feed histories and the supply document record the block's timestamp. A report
    that holds neither has no block time: the site says so and guesses nothing.
    """
    documents = report.documents.model_dump()
    candidates = [documents.get("supply"), *(documents.get("histories") or {}).values()]
    for document in candidates:
        if document and document.get("block") == report.block and document.get("block_timestamp"):
            return datetime.fromtimestamp(int(document["block_timestamp"]), UTC)
    return None


def _age(report: MarketReport, now: datetime) -> tuple[str, bool]:
    """The age of the report's block when the site is built, and whether it is stale."""
    mined = block_time(report)
    if mined is None:
        return "Not recorded in the report", False
    seconds = max(0, int((now - mined).total_seconds()))
    days, hours = seconds // 86_400, seconds // 3_600
    text = f"{days} days" if days >= 2 else f"{hours} hours"
    if seconds > STALE_DAYS * 86_400:
        return f"{text}, older than {STALE_DAYS} days", True
    return text, False


def _sev(severity: str) -> str:
    label = "no finding" if severity == "none" else severity
    return f'<span class="sev sev-{_e(severity)}">{_e(label)}</span>'


def _units(amount: object, decimals: object) -> str | None:
    """A base-unit amount in whole tokens with thousands separators, or None if unknown."""
    if amount is None or not isinstance(decimals, int):
        return None
    whole = Decimal(str(amount)) / Decimal(10) ** decimals
    return f"{whole.quantize(Decimal('0.01')):,.2f}"


def _percent(bps: object) -> str | None:
    return None if bps is None else f"{Decimal(str(bps)) / 100:.2f}%"


def _rank(severity: str) -> int:
    """0 for no finding, then ascending with severity."""
    return 0 if severity == "none" else SEVERITIES.index(severity) + 1


def _title(report: MarketReport) -> str:
    return f"{report.collateral or 'unknown'} / {report.loan or 'unknown'}"


def _slug(report: MarketReport) -> str:
    return f"{report.chain_id}-{report.market_id}"


def _page(title: str, body: str, root: str, generated_at: datetime) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)} | Lendprint risk desk</title>
<link rel="stylesheet" href="{root}style.css">
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header>
<p>Lendprint risk desk</p>
<nav aria-label="Site"><ul>
<li><a href="{root}index.html">Markets</a></li>
<li><a href="{root}backtest/index.html">Backtest</a></li>
<li><a href="{root}{API}/index.json">JSON</a></li>
</ul></nav>
</header>
<main id="main">
{body}
</main>
<footer>
<p>{_e(DISCLAIMER)}</p>
<p>Site generated {_e(_when(generated_at))}. Report format {_e(REPORT_VERSION)}.</p>
</footer>
</body>
</html>
"""


def _table(caption: str, head: list[str], rows: list[list[str]]) -> str:
    """A table in a scroll region. Cells are HTML already; the first cell is the row header."""
    cols = "".join(f'<th scope="col">{h}</th>' for h in head)
    body = "".join(
        f'<tr><th scope="row">{row[0]}</th>' + "".join(f"<td>{c}</td>" for c in row[1:]) + "</tr>"
        for row in rows
    )
    return (
        f'<div class="scroll" role="region" aria-label="{_e(caption)}" tabindex="0">'
        f"<table><caption>{_e(caption)}</caption><thead><tr>{cols}</tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
    )


def _facts(pairs: list[tuple[str, str]]) -> str:
    return (
        '<dl class="facts">' + "".join(f"<dt>{_e(k)}</dt><dd>{v}</dd>" for k, v in pairs) + "</dl>"
    )


def _finding(finding: ReportFinding) -> str:
    cites = "".join(f"<li><code>{_e(pointer)}</code></li>" for pointer in finding.evidence)
    return (
        f'<article class="finding"><h3>{_sev(finding.severity)} {_e(finding.subject)}</h3>'
        f"<p>{_e(finding.explanation)}</p>"
        f'<p class="muted">Rule <code>{_e(finding.rule)}</code>. Evidence, as JSON Pointers '
        f"into the report:</p><ul>{cites}</ul></article>"
    )


def _question(report: MarketReport, key: str, name: str, asks: str) -> str:
    findings = [f for f in report.findings if f.question == key]
    open_rules = [u for u in report.unevaluated if u.question == key]
    parts = [f'<h2 id="{key}">{_e(name)}</h2><p>{_e(asks)}</p>']
    parts.extend(_finding(f) for f in findings)
    if not findings:
        parts.append("<p>No rule fired.</p>")
    if open_rules:
        items = "".join(f"<li><code>{_e(u.rule)}</code>: {_e(u.reason)}</li>" for u in open_rules)
        parts.append(
            f"<details><summary>{len(open_rules)} rules could not be evaluated</summary>"
            f"<ul>{items}</ul></details>"
        )
    return "".join(parts)


def _explanation(report: MarketReport) -> str:
    """The model's wording, if the report has one. Chain text is put back, then escaped."""
    explanation = report.explanation
    if explanation is None:
        return ""
    shown = render_explanation(report.model_dump(mode="json"), explanation.body)
    by = explanation.provenance

    def listed(texts: list[str]) -> str:
        return "<ul>" + "".join(f"<li>{_e(text)}</li>" for text in texts) + "</ul>"

    reasons = [
        f"{_sev(report.findings[i].severity)} <code>{_e(report.findings[i].rule)}</code>: {_e(text)}"
        for i, text in shown.findings
    ]
    edited = len(report.approval.explanation_edits or []) if report.approval else 0
    parts = [
        '<h2 id="explanation">Explanation</h2>',
        (
            '<p class="notice">Written by a language model '
            f"(<code>{_e(by.model)}</code>, prompt {_e(by.prompt_version)}) from the findings below, "
            "which the checks produced. A program checked every number and address it states "
            f"against the report, and the reviewer approved it ({_e(edited)} statements edited). "
            "The findings and severities are not the model's.</p>"
        ),
        listed(shown.summary),
    ]
    if reasons:
        parts += [
            "<h3>Why each finding matters</h3>",
            "<ul>" + "".join(f"<li>{r}</li>" for r in reasons) + "</ul>",
        ]
    if shown.what_would_change:
        parts += ["<h3>What would change the assessment</h3>", listed(shown.what_would_change)]
    if shown.open_questions:
        parts += ["<h3>Open questions</h3>", listed(shown.open_questions)]
    return "\n".join(parts)


def _configuration(report: MarketReport) -> str:
    market = report.documents.market
    decimals = market.loan_token.decimals.value
    exit_ = report.checks.get("exit", {})
    oracle = report.checks.get("oracle_source", {})
    lltv = market.lltv.value
    rows = [
        [
            "Collateral token",
            f"{_e(report.collateral)} <code>{_e(market.collateral_token.address)}</code>",
        ],
        ["Loan token", f"{_e(report.loan)} <code>{_e(market.loan_token.address)}</code>"],
        ["Oracle", f"<code>{_e(market.oracle.address)}</code>"],
        ["Price source", _e(str(oracle.get("classification", "unknown")).replace("_", " "))],
        ["Liquidation LTV", _e(_percent(Decimal(lltv) / Decimal(10**14)) if lltv else "unknown")],
        ["Supplied", _e(_units(market.state.total_supply_assets.value, decimals) or "unknown")],
        ["Borrowed", _e(_units(market.state.total_borrow_assets.value, decimals) or "unknown")],
        ["Utilization", _e(_percent(exit_.get("utilization_bps")) or "unknown")],
    ]
    return _table("Configuration at the block", ["Item", "Value"], rows)


def _stress(report: MarketReport) -> str:
    if not report.stress:
        return "<p>No stress run is stored for this market.</p>"
    decimals = report.documents.market.loan_token.decimals.value
    rows = []
    for result in report.stress:
        scenario, totals = result.get("scenario", {}), result.get("totals", {})
        rows.append(
            [
                f"<code>{_e(scenario.get('name'))}</code><br>{_e(scenario.get('description'))}",
                _e(result.get("fork_block")),
                _e(totals.get("positions_left_unhealthy")),
                _e(_units(totals.get("debt_repaid"), decimals) or "unknown"),
                _e(_units(totals.get("bad_debt_total"), decimals) or "unknown"),
                _e(_percent(totals.get("bad_debt_total_bps_of_supply")) or "unknown"),
            ]
        )
    head = ["Scenario", "Fork block", "Positions left unhealthy", "Debt repaid"]
    head += ["Bad debt and shortfall", "Share of supply"]
    note = (
        '<p class="muted">Amounts are in the loan token. Collateral is sold on one venue only, '
        "so repaid amounts are a floor.</p>"
    )
    return _table("Stress results", head, rows) + note


def _rules(report: MarketReport) -> set[tuple[str, str]]:
    return {(f.rule, f.subject) for f in report.findings}


def _history(history: list[MarketReport], root: str) -> str:
    """Every published report of a market, newest first, with what changed since the one before."""
    rows = []
    for older, newer in zip([None, *history[:-1]], history, strict=True):
        if older is None:
            change = "First published report"
        else:
            added = sorted(_rules(newer) - _rules(older))
            gone = sorted(_rules(older) - _rules(newer))
            change = (
                "; ".join(
                    [f"new: <code>{_e(rule)}</code> ({_e(subject)})" for rule, subject in added]
                    + [f"gone: <code>{_e(rule)}</code> ({_e(subject)})" for rule, subject in gone]
                )
                or "Same findings"
            )
        link = f"{root}{API}/markets/{newer.chain_id}/{newer.market_id}/{newer.block}.json"
        rows.append(
            [
                f'<a href="{_e(link)}">Block {newer.block}</a>',
                _e(_when(newer.generated_at)),
                _sev(newer.severity),
                change,
            ]
        )
    return _table("Published reports", ["Report", "Generated", "Severity", "Change"], rows[::-1])


def _market_page(
    history: list[MarketReport], generated_at: datetime, verification: Path | None = None
) -> str:
    report, root = history[-1], "../../"
    approval = report.approval
    assert approval is not None
    rule_set = ", ".join(
        f"{name} {version}" for name, version in sorted(report.check_versions.items())
    )
    latest = f"{root}{API}/markets/{report.chain_id}/{report.market_id}.json"
    mined = block_time(report)
    facts = _facts(
        [
            ("Chain", _e(_chain(report.chain_id))),
            ("Market id", f"<code>{_e(report.market_id)}</code>"),
            ("Computed at block", _e(report.block)),
            ("Block time", _e(_when(mined)) if mined else "Not recorded in the report"),
            ("Age when this site was built", _e(_age(report, generated_at)[0])),
            ("Report generated", _e(_when(report.generated_at))),
            ("Rule set", _e(rule_set)),
            ("Approved by", f"{_e(approval.reviewer)}, {_e(_when(approval.approved_at))}"),
            ("Highest severity", _sev(report.severity)),
            ("Checked against the chain", _e(sentence(record_for(verification, report)))),
            ("Report as JSON", f'<a href="{_e(latest)}">{_e(report.market_id[:10])}….json</a>'),
        ]
    )
    body = [
        f"<h1>{_e(_title(report))} on {_e(_chain(report.chain_id))}</h1>",
        f'<p class="notice">{_e(DISCLAIMER)}</p>',
        facts,
        _explanation(report),
        *(_question(report, key, name, asks) for key, name, asks in QUESTIONS),
        '<h2 id="configuration">Configuration</h2>',
        _configuration(report),
        '<h2 id="stress">Stress results</h2>',
        _stress(report),
        '<h2 id="history">Change history</h2>',
        _history(history, root),
        '<h2 id="verify">Check it yourself</h2>',
        (
            "<p>Every value in the JSON report cites the chain read it came from. Download the "
            "report and re-execute every read against your own archive node:</p>"
            f"<p><code>riskdesk verify {_e(report.market_id)}.json</code></p>"
        ),
    ]
    return _page(_title(report), "\n".join(body), root, generated_at)


def _index_page(latest: list[MarketReport], generated_at: datetime, skipped: int) -> str:
    rows = [
        [
            f'<a href="markets/{_e(_slug(r))}/index.html">{_e(_title(r))}</a>',
            _e(_chain(r.chain_id)),
            _sev(r.severity),
            _e(len(r.findings)),
            _e(r.block),
            _e(_age(r, generated_at)[0]),
        ]
        for r in latest
    ]
    head = ["Market", "Chain", "Highest severity", "Findings", "Block", "Age of the block"]
    table = (
        _table("Covered markets", head, rows)
        if rows
        else "<p>No approved report is published yet.</p>"
    )
    body = [
        "<h1>Lending market risk reports</h1>",
        (
            "<p>Each report answers three questions about one lending market at one block: is "
            "the price right, who controls the collateral, and can lenders leave. Every claim "
            "cites the chain read behind it.</p>"
        ),
        f'<p class="notice">{_e(DISCLAIMER)}</p>',
        table,
        '<p class="muted">Only reports a person approved are published.'
        + (f" {skipped} report files were left out." if skipped else "")
        + "</p>",
    ]
    return _page("Markets", "\n".join(body), "", generated_at)


def _backtest_page(board: dict[str, Any], generated_at: datetime) -> str:
    result, target = board["result"], board["target"]
    versions = ", ".join(f"{k} {v}" for k, v in sorted(board["check_versions"].items()))
    incidents = [
        [
            _e(i["title"]),
            f"{_e(i['block'])} ({_e(i['days_ahead'])} days ahead)",
            "yes" if i["flagged_high"] else "no",
            "yes" if i["cause_flagged_high"] else "no",
            ", ".join(f"<code>{_e(rule)}</code>" for rule in i["high_rules"]) or "none",
        ]
        for i in board["incidents"]
    ]
    body = [
        "<h1>Backtest scoreboard</h1>",
        (
            "<p>Every rule run on past incidents, at a block at least seven days before each, "
            "and on markets with no known incident. Misses are published.</p>"
        ),
        f'<p class="notice">{_e(board["rules_note"])}</p>',
        _facts(
            [
                (
                    "Incidents flagged high",
                    (
                        f"{_e(result['incidents_flagged_high'])} of {_e(result['incidents'])} "
                        f"(target {_e(target['incidents_flagged_high'])})"
                    ),
                ),
                (
                    "Healthy markets with a high finding",
                    (
                        f"{_e(result['healthy_markets_with_high'])} of "
                        f"{_e(result['healthy_markets_read'])}, {_e(result['healthy_high_percent'])}% "
                        f"(target at most {_e(target['healthy_high_percent_at_most'])}%)"
                    ),
                ),
                ("Rule set", _e(versions)),
                ("Full result", f'<a href="../{API}/backtest.json">backtest.json</a>'),
            ]
        ),
        _table(
            "Incidents",
            ["Incident", "Block checked", "Flagged high", "By a rule on the cause", "High rules"],
            incidents,
        ),
    ]
    return _page("Backtest scoreboard", "\n".join(body), "../", generated_at)


def load_reports(directory: Path) -> tuple[list[MarketReport], dict[str, str]]:
    """The publishable reports under ``directory``, and why each other file was left out.

    A file that is not a market report raises ``ValueError``: the directory holds reports
    only, so anything else is a mistake to fix and not content to skip.
    """
    published: list[MarketReport] = []
    skipped: dict[str, str] = {}
    for path in sorted(directory.rglob("*.json")):
        try:
            report = MarketReport.model_validate_json(path.read_text())
        except ValueError as exc:
            raise ValueError(f"{path} is not a market report: {exc}") from exc
        reason = why_not_publishable(report)
        if reason is None:
            published.append(report)
        else:
            skipped[str(path)] = reason
    return published, skipped


def build_site(
    reports: Path,
    out: Path,
    generated_at: datetime,
    scoreboard: Path | None = None,
    verification: Path | None = None,
) -> Built:
    """Write the site for the approved reports under ``reports`` into ``out``.

    ``verification`` is a directory of records written by ``riskdesk verify-reports``.
    """
    published, skipped = load_reports(reports)
    built = Built(out=out, skipped=skipped, reports=len(published))
    by_market: dict[tuple[int, str], list[MarketReport]] = {}
    for report in published:
        by_market.setdefault((report.chain_id, report.market_id), []).append(report)
    for history in by_market.values():
        history.sort(key=lambda r: (r.block, r.generated_at))
    latest = [history[-1] for history in by_market.values()]
    latest.sort(key=lambda r: (-_rank(r.severity), _title(r), r.market_id))
    built.markets = len(latest)

    def write(relative: str, text: str) -> None:
        path = out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        (built.json_files if relative.endswith(".json") else built.pages).append(relative)

    board = json.loads(scoreboard.read_text()) if scoreboard else None
    write("style.css", CSS.strip() + "\n")
    write("index.html", _index_page(latest, generated_at, len(skipped)))
    for history in by_market.values():
        current = history[-1]
        write(
            f"markets/{_slug(current)}/index.html",
            _market_page(history, generated_at, verification),
        )
        base = f"{API}/markets/{current.chain_id}/{current.market_id}"
        write(f"{base}.json", dumps(current))
        for report in history:
            write(f"{base}/{report.block}.json", dumps(report))
    if board is not None:
        write("backtest/index.html", _backtest_page(board, generated_at))
        write(f"{API}/backtest.json", json.dumps(board, indent=2, sort_keys=True) + "\n")
    write(f"{API}/schema/market-report.schema.json", json_schema())
    index = {
        "api_version": "1",
        "generated_at": generated_at.isoformat(),
        "report_version": REPORT_VERSION,
        "disclaimer": DISCLAIMER,
        "schema": "schema/market-report.schema.json",
        "backtest": "backtest.json" if board is not None else None,
        "markets": [
            {
                "chain_id": r.chain_id,
                "market_id": r.market_id,
                "collateral": r.collateral,
                "loan": r.loan,
                "block": r.block,
                "generated_at": r.generated_at.isoformat(),
                "block_time": mined.isoformat() if (mined := block_time(r)) else None,
                "verification": record_for(verification, r),
                "severity": r.severity,
                "findings": len(r.findings),
                "check_versions": r.check_versions,
                "report": f"markets/{r.chain_id}/{r.market_id}.json",
                "history": [
                    {
                        "block": h.block,
                        "severity": h.severity,
                        "report": f"markets/{h.chain_id}/{h.market_id}/{h.block}.json",
                    }
                    for h in by_market[(r.chain_id, r.market_id)]
                ],
            }
            for r in latest
        ],
    }
    write(f"{API}/index.json", json.dumps(index, indent=2, sort_keys=True) + "\n")
    return built
