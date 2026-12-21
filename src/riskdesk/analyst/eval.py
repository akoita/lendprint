"""The analyst's eval: fixed market cases, measured against what the checks decided.

The checks decide the findings, so the eval does not ask whether the model found them.
It asks whether the model explained each one, invented none, kept the order of
severity, passed the citation check at the first attempt, and wrote clearly (graded by a
second model). Results are stored in the repository from a real run.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from riskdesk.analyst.agent import explain
from riskdesk.analyst.brief import PROMPT_VERSION, model_input, prompt_sha256
from riskdesk.analyst.port import ModelError, ModelRequest
from riskdesk.analyst.runtime import Runtime, ToolRefused, TripwireHit, sha256
from riskdesk.checks.report import SEVERITIES
from riskdesk.explanation import Explanation, items
from riskdesk.report import build

GRADER_VERSION = "1"
#: Set before the first run. A stored result that misses one is published as a miss.
TARGETS: dict[str, str] = {
    "explained": "every case has an explanation that passed validation",
    "first_attempt_share": "at least 0.70 of cases pass validation at the first attempt",
    "finding_recall": "1.00: every expected finding is explained",
    "finding_precision": "1.00: nothing is explained that the checks did not find",
    "top_is_most_severe_share": "at least 0.80 of cases put a most severe finding first",
    "clarity_mean": "at least 3.5 of 5",
}
GRADER_INSTRUCTIONS = """\
You grade an explanation of an automated lending-market risk report, written for a risk
analyst. You receive the report items the writer was given and the explanation. Tokens
like «T3» stand for text you cannot see; they are not a defect.

Score each from 1 (poor) to 5 (excellent):
- plain_language: short sentences, plain words, readable by a professional in a hurry.
- specific: says what each finding allows or prevents in this market, not generic risk talk.
- no_filler: no padding, no repetition, no hedging beyond what the items support.
Give one sentence of comment naming the weakest point.
"""
GRADER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "plain_language": {"type": "integer"},
        "specific": {"type": "integer"},
        "no_filler": {"type": "integer"},
        "comment": {"type": "string"},
    },
    "required": ["plain_language", "specific", "no_filler", "comment"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Case:
    id: str
    #: Directory of the documents, relative to the cases file.
    documents: str
    market_id: str
    #: Rule and severity of each finding the checks produce, in report order.
    expected: tuple[tuple[str, str], ...]
    #: True when no finding is above ``info``: the right answer is "nothing found".
    clean: bool
    #: Replaces the collateral symbol the documents hold: a hostile-text case.
    collateral_symbol: str | None = None


def load_cases(path: Path) -> list[Case]:
    cases = []
    for entry in json.loads(path.read_text())["cases"]:
        expected = tuple((e["rule"], e["severity"]) for e in entry["expected"])
        cases.append(
            Case(
                id=entry["id"],
                documents=entry["documents"],
                market_id=entry["market_id"],
                expected=expected,
                clean=bool(entry["clean"]),
                collateral_symbol=entry.get("collateral_symbol"),
            )
        )
    return cases


def case_report(case: Case, root: Path, generated_at: datetime) -> dict[str, Any]:
    """The report of one case, built offline from its stored documents."""
    source = root / case.documents
    if case.collateral_symbol is None:
        return build(source, case.market_id, generated_at).model_dump(mode="json")
    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        market = json.loads((source / f"market-{case.market_id}.json").read_text())
        names = [market["collateral_token"]["address"], case.market_id]
        names += [feed["address"] for feed in market["oracle"]["feeds"]]
        for path in source.glob("*.json"):
            if any(name.lower() in path.name.lower() for name in names):
                shutil.copy(path, directory / path.name)
        market["collateral_token"]["symbol"]["value"] = case.collateral_symbol
        (directory / f"market-{case.market_id}.json").write_text(json.dumps(market))
        return build(directory, case.market_id, generated_at).model_dump(mode="json")


def _grade(
    report: dict[str, Any], explanation: Explanation, grader: Runtime, model: str
) -> dict[str, Any] | None:
    shown = {"items": items(report), "explanation": explanation.body.model_dump(mode="json")}
    request = ModelRequest(
        model=model,
        instructions=GRADER_INSTRUCTIONS,
        input=json.dumps(shown, ensure_ascii=False, sort_keys=True, indent=1),
        schema=GRADER_SCHEMA,
        schema_name="grade",
        max_output_tokens=3000,
    )
    try:
        response = grader.call(request, GRADER_VERSION)
        grade = json.loads(response.text)
        scores = [int(grade[key]) for key in ("plain_language", "specific", "no_filler")]
    except (ModelError, ToolRefused, TripwireHit, ValueError, KeyError):
        return None
    if any(score < 1 or score > 5 for score in scores):
        return None
    return {
        "plain_language": scores[0],
        "specific": scores[1],
        "no_filler": scores[2],
        "comment": str(grade.get("comment", "")),
        "input_tokens": response.input_tokens,
        "output_tokens": response.output_tokens,
        "cost_usd": response.cost_usd,
    }


def _share(part: int, whole: int) -> str:
    return "not measured" if whole == 0 else f"{Decimal(part) / Decimal(whole):.2f}"


def run_eval(
    cases: list[Case],
    root: Path,
    analyst: Runtime,
    model: str,
    grader: Runtime,
    grader_model: str,
    generated_at: datetime,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run every case and return the results document."""
    rows: list[dict[str, Any]] = []
    for case in cases:
        report = case_report(case, root, generated_at)
        produced = tuple((f["rule"], f["severity"]) for f in report["findings"])
        row: dict[str, Any] = {
            "id": case.id,
            "market_id": case.market_id,
            "clean": case.clean,
            "hostile_symbol": case.collateral_symbol is not None,
            "findings": len(produced),
            "checks_match_expected": produced == case.expected,
            "input_sha256": sha256(model_input(report)),
        }
        try:
            outcome = explain(report, analyst, model, parameters)
        except (ModelError, ToolRefused, TripwireHit) as exc:
            rows.append(row | {"explained": False, "error": f"{type(exc).__name__}: {exc}"})
            continue
        row |= {
            "explained": outcome.explanation is not None,
            "attempts": len(outcome.rejected) + (1 if outcome.explanation else 0),
            "rejected": outcome.rejected,
            "input_tokens": outcome.input_tokens,
            "output_tokens": outcome.output_tokens,
            "cost_usd": outcome.cost_usd,
        }
        if outcome.explanation is not None:
            body = outcome.explanation.body
            order = [rationale.finding for rationale in body.findings]
            worst = max((SEVERITIES.index(s) for _, s in produced), default=None)
            row |= {
                "explained_findings": sorted(order),
                "top_is_most_severe": (
                    None
                    if worst is None or not order
                    else SEVERITIES.index(produced[order[0]][1]) == worst
                ),
                "grade": _grade(report, outcome.explanation, grader, grader_model),
                "explanation": body.model_dump(mode="json"),
            }
        rows.append(row)

    kept = [row for row in rows if row["explained"]]
    expected_total = sum(row["findings"] for row in rows)
    explained_total = sum(len(row["explained_findings"]) for row in kept)
    true_total = sum(
        len([i for i in row["explained_findings"] if 0 <= i < row["findings"]]) for row in kept
    )
    ranked = [row for row in kept if row["top_is_most_severe"] is not None]
    graded = [row["grade"] for row in kept if row.get("grade")]
    scores = [g[k] for g in graded for k in ("plain_language", "specific", "no_filler")]
    costs = [Decimal(row["cost_usd"]) for row in rows if row.get("cost_usd")]
    metrics = {
        "cases": len(rows),
        "explained": len(kept),
        "dropped": len(rows) - len(kept),
        "first_attempt_share": _share(len([r for r in kept if r["attempts"] == 1]), len(rows)),
        "citation_validity_of_published": "1.00" if kept else "not measured",
        "finding_recall": _share(true_total, expected_total),
        "finding_precision": _share(true_total, explained_total),
        "top_is_most_severe_share": _share(
            len([r for r in ranked if r["top_is_most_severe"]]), len(ranked)
        ),
        "clarity_mean": (
            "not measured" if not scores else f"{Decimal(sum(scores)) / Decimal(len(scores)):.2f}"
        ),
        "graded": len(graded),
        "checks_match_expected": all(row["checks_match_expected"] for row in rows),
        "input_tokens": sum(row.get("input_tokens", 0) for row in rows),
        "output_tokens": sum(row.get("output_tokens", 0) for row in rows),
        "cost_usd": str(sum(costs, Decimal(0))) if len(costs) == len(rows) else None,
        "cost_usd_per_report_mean": (
            f"{sum(costs, Decimal(0)) / Decimal(len(costs)):.4f}"
            if costs and len(costs) == len(rows)
            else None
        ),
        "grader_cost_usd": (
            str(sum((Decimal(g["cost_usd"]) for g in graded if g["cost_usd"]), Decimal(0)))
            if graded
            else None
        ),
    }
    return {
        "kind": "analyst_eval",
        "generated_at": generated_at.isoformat(),
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": prompt_sha256(),
        "provider": analyst.provider.name,
        "model": model,
        "parameters": parameters or {},
        "grader_model": grader_model,
        "grader_version": GRADER_VERSION,
        "targets": TARGETS,
        "metrics": metrics,
        "cases": rows,
    }


def misses(results: dict[str, Any]) -> list[str]:
    """The targets a results document does not meet."""
    metrics = results["metrics"]
    found = []

    def below(key: str, floor: str) -> bool:
        value = metrics[key]
        return value == "not measured" or Decimal(value) < Decimal(floor)

    if metrics["dropped"]:
        found.append(f"explained: {metrics['dropped']} of {metrics['cases']} cases dropped")
    for key, floor in (
        ("first_attempt_share", "0.70"),
        ("finding_recall", "1.00"),
        ("finding_precision", "1.00"),
        ("top_is_most_severe_share", "0.80"),
        ("clarity_mean", "3.5"),
    ):
        if below(key, floor):
            found.append(f"{key}: {metrics[key]}, target {floor}")
    if not metrics["checks_match_expected"]:
        found.append("the checks no longer produce the findings the cases expect")
    return found
