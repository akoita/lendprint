"""Check the published reports against the chain again, and keep the result as a record.

``riskdesk verify`` re-executes every read a document cites. This module runs it on each
approved report and writes one small JSON record per report, which the site shows. The
three results are kept apart on purpose: a report whose reads could not be made is
``not_verified``, never ``verified``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from riskdesk.adapters.evm import Rpc
from riskdesk.report import MarketReport, why_not_publishable
from riskdesk.schema.market_config import dumps
from riskdesk.verify import plan, verify

KIND = "report_verification"
VERIFIED, DIFFERENT, NOT_VERIFIED = "verified", "different", "not_verified"
#: How many differences or failed reads a record names. The counts are always complete.
DETAILS = 10


def verify_report(
    report: MarketReport, rpc_for: Callable[[int], Rpc | None], now: datetime
) -> dict[str, Any]:
    """Re-execute every read of one approved report; return the record of what happened."""
    assert report.approval is not None
    result = verify(plan({"report": json.loads(dumps(report))}), rpc_for)
    different = [*result.mismatched, *result.plan.inconsistent]
    outcome = {0: VERIFIED, 1: DIFFERENT}.get(result.exit_code, NOT_VERIFIED)
    # A failed read's message comes from the node. The record is published, so it names
    # differences only and gives failures as a count.
    named = different if outcome == DIFFERENT else []
    return {
        "kind": KIND,
        "chain_id": report.chain_id,
        "market_id": report.market_id,
        "block": report.block,
        "content_sha256": report.approval.content_sha256,
        "checked_at": now.isoformat(),
        "result": outcome,
        "reads": {
            "matched": result.matched,
            "different": len(different),
            "failed": len(result.failed),
        },
        "details": [f"{d.pointer}: {d.call} on {d.address}: {d.detail}" for d in named[:DETAILS]],
    }


def approved_reports(directory: Path) -> list[MarketReport]:
    """Every publishable report under ``directory``. Drafts and changed reports are left out."""
    found = []
    for path in sorted(directory.rglob("*.json")):
        report = MarketReport.model_validate_json(path.read_text())
        if why_not_publishable(report) is None:
            found.append(report)
    return found


def record_path(directory: Path, chain_id: int, market_id: str, block: int) -> Path:
    return directory / str(chain_id) / market_id / f"{block}.json"


def verify_reports(
    reports: Path, out: Path, rpc_for: Callable[[int], Rpc | None], now: datetime
) -> list[dict[str, Any]]:
    """Verify each approved report under ``reports``; write one record per report in ``out``."""
    records = []
    for report in approved_reports(reports):
        record = verify_report(report, rpc_for, now)
        path = record_path(out, report.chain_id, report.market_id, report.block)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
        records.append(record)
    return records


def record_for(directory: Path | None, report: MarketReport) -> dict[str, Any] | None:
    """The record of this exact report, or ``None``.

    A record made for other content, or a file that is not a record, counts as no record:
    the site then says the report was not checked, which is the safe reading.
    """
    if directory is None or report.approval is None:
        return None
    path = record_path(directory, report.chain_id, report.market_id, report.block)
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("kind") != KIND:
        return None
    if record.get("content_sha256") != report.approval.content_sha256:
        return None
    if record.get("result") not in (VERIFIED, DIFFERENT, NOT_VERIFIED):
        return None
    return record


def sentence(record: dict[str, Any] | None) -> str:
    """One sentence a reader can act on. Never says more than the record holds."""
    if record is None:
        return "Not checked against the chain since it was published"
    day = str(record["checked_at"])[:10]
    reads = record["reads"]
    total = reads["matched"] + reads["different"] + reads["failed"]
    if record["result"] == VERIFIED:
        return f"Checked on {day}: all {total} reads gave the recorded answer"
    if record["result"] == DIFFERENT:
        return (
            f"Checked on {day}: {reads['different']} of {total} reads or values differ "
            "from the report"
        )
    return (
        f"Not verified on {day}: {reads['failed']} of {total} reads could not be made, "
        "so nothing is claimed"
    )
