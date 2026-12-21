"""The market report: every check on one market at one block, in one self-contained file.

A report holds the documents the readers wrote, the findings of every check and, when a
stress run exists, its results. Each finding cites JSON Pointers into the report itself,
so a consumer needs nothing else to follow a claim back to the chain read behind it, and
``riskdesk verify`` can re-execute the whole file.

A report is a ``draft`` until a person approves it. Approval records the reviewer and a
hash of the content; a report whose content changed after approval is no longer approved.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks import backing, control, exit, liveness, oracle, supply
from riskdesk.checks.report import SEVERITIES, Severity
from riskdesk.explanation import Edit, Explanation
from riskdesk.explanation import edits as explanation_edits
from riskdesk.explanation import problems as explanation_problems
from riskdesk.schema.market_config import (
    SCHEMA_VERSION,
    FeedHistory,
    Market,
    MarketQuote,
    TokenBacking,
    TokenControl,
    TokenSupply,
)

REPORT_VERSION: Literal["1.1.0"] = "1.1.0"
DISCLAIMER = (
    "Automated analysis of public chain state at one block. It can be wrong, incomplete or "
    "out of date. It is not financial, legal or investment advice."
)
Question = Literal["price", "control", "exit"]
#: Which of the desk's three questions each check answers.
QUESTION_OF: dict[str, Question] = {
    "oracle_source": "price",
    "feed_liveness": "price",
    "collateral_control": "control",
    "collateral_backing": "control",
    "collateral_supply": "control",
    "exit": "exit",
}
CHECKS = (oracle, liveness, control, backing, supply, exit)
#: Where a check's pointer lands inside ``documents``. Anything else points into the market.
_OTHER_DOCUMENTS = {
    "control": "control",
    "backing": "backing",
    "supply": "supply",
    "quote": "quote",
    "history": "histories",
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReportFinding(_Model):
    """One rule that fired. ``evidence`` holds JSON Pointers into this report."""

    question: Question
    check: str
    rule: str
    severity: Severity
    subject: str
    explanation: str
    values: dict[str, str]
    evidence: list[str]


class ReportUnevaluated(_Model):
    """A rule that applies but could not be decided from the documents, and why."""

    question: Question
    check: str
    rule: str
    reason: str
    evidence: list[str]


class Documents(_Model):
    """What the readers wrote, unchanged. A document that was not read is ``null``."""

    market: Market
    #: Feed address -> its update history.
    histories: dict[str, FeedHistory]
    control: TokenControl | None
    backing: TokenBacking | None
    supply: TokenSupply | None
    quote: MarketQuote | None


class Approval(_Model):
    reviewer: str
    approved_at: datetime
    #: ``content_sha256`` of the report at approval.
    content_sha256: str
    note: str | None = None
    #: What the reviewer changed in the model's explanation. ``null`` when the report
    #: has no explanation.
    explanation_edits: list[Edit] | None = None


class MarketReport(_Model):
    #: 1.1.0 added ``explanation`` and ``approval.explanation_edits``, both optional.
    report_version: Literal["1.0.0", "1.1.0"] = REPORT_VERSION
    kind: Literal["market_report"] = "market_report"
    chain_id: int
    block: int
    market_id: str
    collateral: str | None
    loan: str | None
    generated_at: datetime
    schema_version: str
    #: The rule set: check name -> version.
    check_versions: dict[str, str]
    #: The highest severity among the findings, or ``none``.
    severity: Severity | Literal["none"]
    findings: list[ReportFinding]
    unevaluated: list[ReportUnevaluated]
    #: Check name -> what the check reports besides findings (classification, sales, ...).
    checks: dict[str, dict[str, Any]]
    #: Stress runner results for this market, as the runner wrote them.
    stress: list[dict[str, Any]]
    documents: Documents
    disclaimer: str
    #: A model's wording of the findings, or ``null``. Never a source of findings.
    explanation: Explanation | None = None
    status: Literal["draft", "approved"] = "draft"
    approval: Approval | None = None


def to_report_pointer(pointer: str) -> str:
    """A check's pointer, as a JSON Pointer into the report."""
    head = pointer.split("/")[1] if pointer.startswith("/") else ""
    if head in _OTHER_DOCUMENTS:
        return f"/documents/{_OTHER_DOCUMENTS[head]}" + pointer[len(head) + 1 :]
    return "/documents/market" + pointer


def resolve(document: object, pointer: str) -> object:
    """The value at a JSON Pointer (RFC 6901). Raises ``LookupError`` when there is none."""
    node = document
    for part in pointer.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, list):
            node = node[int(key)] if key.isdigit() and int(key) < len(node) else _missing(pointer)
        elif isinstance(node, dict) and key in node:
            node = node[key]
        else:
            _missing(pointer)
    return node


def _missing(pointer: str) -> object:
    raise LookupError(f"nothing at {pointer}")


def _load(path: Path, model: type[Any]) -> Any:
    return model.model_validate_json(path.read_text()) if path.exists() else None


def build(directory: Path, market_id: str, generated_at: datetime) -> MarketReport:
    """Run every check on the documents of one market in ``directory``.

    The directory holds what the reading commands wrote: ``market-<id>.json`` and, when they
    were read, ``feed-<address>.json``, ``token-``, ``backing-`` and ``supply-<token>.json``,
    ``quote-<id>.json`` and ``stress-<id>-<scenario>.json``. A missing document is not an
    error: the rules that need it are reported as unevaluated.
    """
    market_id = market_id.lower()
    market: Market | None = _load(directory / f"market-{market_id}.json", Market)
    if market is None:
        raise FileNotFoundError(f"no market-{market_id}.json in {directory}")
    token = market.collateral_token.address.lower()
    histories: dict[str, FeedHistory] = {
        feed.address: history
        for feed in market.oracle.feeds
        if (history := _load(directory / f"feed-{feed.address.lower()}.json", FeedHistory))
        is not None
    }
    token_control = _load(directory / f"token-{token}.json", TokenControl)
    token_backing = _load(directory / f"backing-{token}.json", TokenBacking)
    token_supply = _load(directory / f"supply-{token}.json", TokenSupply)
    quote = _load(directory / f"quote-{market_id}.json", MarketQuote)
    results: list[Any] = [
        oracle.check_oracle(market),
        liveness.check_liveness(market, histories),
        control.check_control(market, token_control),
        backing.check_backing(market, token_backing),
        supply.check_supply(market, token_supply, token_control, token_backing),
        exit.check_exit(market, None, quote=quote),
    ]
    findings = [
        ReportFinding(
            question=QUESTION_OF[result.check],
            check=result.check,
            rule=f.rule,
            severity=f.severity,
            subject=f.subject,
            explanation=f.explanation,
            values=f.values,
            evidence=[to_report_pointer(p) for p in f.evidence],
        )
        for result in results
        for f in result.findings
    ]
    findings.sort(key=lambda f: (-SEVERITIES.index(f.severity), f.rule, f.subject))
    unevaluated = [
        ReportUnevaluated(
            question=QUESTION_OF[result.check],
            check=result.check,
            rule=u.rule,
            reason=u.reason,
            evidence=[to_report_pointer(p) for p in u.evidence],
        )
        for result in results
        for u in result.unevaluated
    ]
    unevaluated.sort(key=lambda u: (u.rule, u.reason))
    stress = []
    for path in sorted(directory.glob(f"stress-{market_id}-*.json")):
        result = json.loads(path.read_text())
        if str(result.get("market_id", "")).lower() != market_id:
            raise ValueError(f"{path.name} is a stress result of another market")
        stress.append(result)
    return MarketReport(
        chain_id=market.chain_id,
        block=market.block,
        market_id=market.market_id,
        collateral=market.collateral_token.symbol.value,
        loan=market.loan_token.symbol.value,
        generated_at=generated_at,
        schema_version=SCHEMA_VERSION,
        check_versions={check.__name__.rsplit(".", 1)[1]: check.CHECK_VERSION for check in CHECKS},
        severity=max((f.severity for f in findings), key=SEVERITIES.index, default="none"),
        findings=findings,
        unevaluated=unevaluated,
        checks={
            result.check: result.model_dump(
                mode="json",
                exclude={"findings", "unevaluated", "check", "chain_id", "block", "market_id"},
            )
            for result in results
        },
        stress=stress,
        documents=Documents(
            market=market,
            histories=histories,
            control=token_control,
            backing=token_backing,
            supply=token_supply,
            quote=quote,
        ),
        disclaimer=DISCLAIMER,
    )


def content_sha256(report: MarketReport) -> str:
    """A hash of everything in the report except its status and approval."""
    content = report.model_dump(mode="json", exclude={"status", "approval"})
    if content["explanation"] is None:
        # A report without an explanation hashes as it did before the field existed.
        del content["explanation"]
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def approve(
    report: MarketReport, reviewer: str, approved_at: datetime, note: str | None = None
) -> MarketReport:
    """The report, approved by ``reviewer`` as it stands now."""
    if not reviewer.strip():
        raise ValueError("an approval needs a reviewer")
    if report.explanation is not None:
        found = explanation_problems(report.model_dump(mode="json"), report.explanation.body)
        if found:
            raise ValueError("the explanation does not hold: " + "; ".join(found))
    approval = Approval(
        reviewer=reviewer.strip(),
        approved_at=approved_at,
        content_sha256=content_sha256(report),
        note=note,
        explanation_edits=(
            None
            if report.explanation is None
            else explanation_edits(report.explanation.generated, report.explanation.body)
        ),
    )
    return report.model_copy(update={"status": "approved", "approval": approval})


def why_not_publishable(report: MarketReport) -> str | None:
    """Why a report must not be published, or ``None`` when it may be."""
    if report.status != "approved" or report.approval is None:
        return "it is a draft: no one has approved it"
    if report.approval.content_sha256 != content_sha256(report):
        return "its content changed after it was approved"
    if report.explanation is not None:
        found = explanation_problems(report.model_dump(mode="json"), report.explanation.body)
        if found:
            return "its explanation states something the report does not hold: " + found[0]
    return None


def json_schema() -> str:
    """The published JSON Schema of a market report."""
    schema = MarketReport.model_json_schema()
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": f"riskdesk market report {REPORT_VERSION}",
        **schema,
    }
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"
