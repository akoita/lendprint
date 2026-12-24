"""Backtest the guard: would ``check-move`` have stopped a deposit before past incidents?

Offline and deterministic. For each market of the backtest (the incident markets and the
healthy set in ``tests/snapshots/backtest/cases.json``), it builds the market report from
the documents stored at the pinned block, at least seven days before the incident, and
asks the guard about a deposit of ``DEPOSIT_UNITS`` whole loan tokens under a mandate.
The mandate's cap is set to that amount for every loan token, so the verdict rests on the
market, not on the cap.

A warning is a ``stop``: the agent would not have made the deposit. An ``ask`` is counted
apart: a person would have been asked. The stop rule of milestone I: if the guard misses
(does not stop) more than one incident, the result says ``stop``.

What it does not do: run the guard daily over each incident's history. That needs the
documents read at every day's block, and the backtest holds one block per incident.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from riskdesk.backtest import Cases
from riskdesk.guard import Mandate, Move, Source, check_market_move
from riskdesk.report import build

GUARD_BACKTEST_VERSION = "1.0.0"
#: The deposit asked about, in whole tokens of the market's loan token.
DEPOSIT_UNITS = 100_000
#: Misses allowed before the milestone's stop rule says stop.
MISSES_ALLOWED = 1


def _report(
    root: Path, chain_id: int, block: int, market_id: str, at: datetime
) -> dict[str, Any] | None:
    """The market report built from the documents stored for that block, or None."""
    directory = root / f"{chain_id}-{block}"
    if not (directory / f"market-{market_id}.json").exists():
        return None
    report: dict[str, Any] = build(directory, market_id, at).model_dump(mode="json")
    return report


def _judge(
    root: Path, mandate: Mandate, chain_id: int, block: int, market_id: str, at: datetime
) -> dict[str, Any]:
    report = _report(root, chain_id, block, market_id, at)
    if report is None:
        return {"market_id": market_id, "read": False}
    market = report["documents"]["market"]
    loan = str(market["loan_token"]["address"]).lower()
    decimals = market["loan_token"]["decimals"].get("value")
    amount = DEPOSIT_UNITS * 10 ** int(decimals if decimals is not None else 18)
    capped = mandate.model_copy(update={"max_amount": {loan: amount}, "assets": None})
    move = Move(chain_id=chain_id, action="deposit", market_id=market_id, amount=amount)
    answer = check_market_move(move, capped, Source(report, live=False), [], at)
    body = answer.to_json()
    return {
        "market_id": market_id,
        "read": True,
        "collateral": report["collateral"],
        "loan": report["loan"],
        "verdict": answer.verdict,
        "stop_checks": sorted({r["check"] for r in body["reasons"] if r["verdict"] == "stop"}),
        "ask_checks": sorted({r["check"] for r in body["reasons"] if r["verdict"] == "ask"}),
    }


def run(root: Path, mandate: Mandate, generated_at: datetime) -> dict[str, Any]:
    """The guard's verdict on every backtest market, and the counts."""
    cases = Cases.model_validate_json((root / "cases.json").read_text())
    incidents: list[dict[str, Any]] = []
    judged = 0
    for case in cases.incidents:
        markets = [
            _judge(root, mandate, case.chain_id, case.block, m.market_id, case.block_time)
            for m in case.markets
        ]
        judged += sum(1 for m in markets if m["read"])
        verdicts = [m["verdict"] for m in markets if m["read"]]
        worst = "stop" if "stop" in verdicts else "ask" if "ask" in verdicts else "go"
        incidents.append(
            {
                "id": case.id,
                "title": case.title,
                "happened_at": case.happened_at.isoformat(),
                "block": case.block,
                "block_time": case.block_time.isoformat(),
                "days_ahead": (case.happened_at - case.block_time).days,
                "verdict": worst,
                "markets": markets,
            }
        )
    healthy = [
        _judge(
            root, mandate, cases.healthy.chain_id, cases.healthy.block, m, cases.healthy.block_time
        )
        for m in cases.healthy.markets
    ]
    read = [m for m in healthy if m["read"]]
    stopped = [i for i in incidents if i["verdict"] == "stop"]
    warned = [i for i in incidents if i["verdict"] in ("stop", "ask")]
    misses = len(incidents) - len(stopped)
    return {
        "guard_backtest_version": GUARD_BACKTEST_VERSION,
        "generated_at": generated_at.isoformat(),
        "mandate_sha256": mandate.digest(),
        "deposit_units": DEPOSIT_UNITS,
        "incidents": incidents,
        "healthy": {
            "chain_id": cases.healthy.chain_id,
            "block": cases.healthy.block,
            "block_time": cases.healthy.block_time.isoformat(),
            "markets": healthy,
        },
        "result": {
            "incidents": len(incidents),
            "incidents_stopped": len(stopped),
            "incidents_stopped_or_asked": len(warned),
            "incidents_missed": misses,
            "healthy_markets_read": len(read),
            "healthy_stopped": sum(1 for m in read if m["verdict"] == "stop"),
            "healthy_asked": sum(1 for m in read if m["verdict"] == "ask"),
            "healthy_go": sum(1 for m in read if m["verdict"] == "go"),
            "markets": len(read) + judged,
            "stop_rule": f"stop if the guard misses more than {MISSES_ALLOWED} incident",
            "stop_rule_verdict": "stop" if misses > MISSES_ALLOWED else "continue",
        },
    }


def dumps(result: dict[str, Any]) -> str:
    return json.dumps(result, indent=2, sort_keys=True) + "\n"


def render(result: dict[str, Any], command: str) -> str:
    """The dated Markdown page. Every number comes from ``result``."""
    r = result["result"]
    date = result["generated_at"][:10]
    lines = [
        "# Guard backtest: would check-move have stopped a deposit in time?",
        "",
        (
            "For someone deciding how far to trust `check-move` "
            "([the guard](check-move.md)). Generated by a command from stored documents, "
            "never by hand:"
        ),
        "",
        "```bash",
        command,
        "```",
        "",
        (
            f"Run of {date}. Mandate `{result['mandate_sha256'][:16]}…` "
            f"([sample](../../../config/mandate.example.json)), with its cap set to the deposit: "
            f"{result['deposit_units']:,} whole loan tokens into each market, at the backtest's "
            "pinned block, at least a week before each incident."
        ),
        "",
        "## Result",
        "",
        "| Measure | Count |",
        "|---|---|",
        f"| Incidents where the guard said stop | {r['incidents_stopped']} of {r['incidents']} |",
        (
            f"| Incidents where it said stop or ask a person | "
            f"{r['incidents_stopped_or_asked']} of {r['incidents']} |"
        ),
        (
            f"| Healthy markets where it said stop (false alarms) | "
            f"{r['healthy_stopped']} of {r['healthy_markets_read']} |"
        ),
        (
            f"| Healthy markets where it asked a person | "
            f"{r['healthy_asked']} of {r['healthy_markets_read']} |"
        ),
        f"| Healthy markets where it said go | {r['healthy_go']} of {r['healthy_markets_read']} |",
        f"| Markets judged | {r['markets']} |",
        "",
        (
            f"**Stop rule** ({r['stop_rule']}): **{r['stop_rule_verdict']}**. "
            f"The guard missed {r['incidents_missed']} of {r['incidents']} incidents."
        ),
        "",
        "## Incidents",
        "",
        "| Incident | Days ahead | Verdict | Markets | Why it stopped |",
        "|---|---|---|---|---|",
    ]
    for incident in result["incidents"]:
        names = ", ".join(
            f"{m.get('collateral', '?')}/{m.get('loan', '?')}"
            for m in incident["markets"]
            if m["read"]
        )
        why = sorted({c for m in incident["markets"] if m["read"] for c in m["stop_checks"]})
        lines.append(
            f"| {incident['title']} | {incident['days_ahead']} | {incident['verdict']} | "
            f"{names} | {', '.join(f'`{c}`' for c in why) or 'none'} |"
        )
    stops = [m for m in result["healthy"]["markets"] if m["read"] and m["verdict"] == "stop"]
    lines += ["", "## False alarms", ""]
    if stops:
        lines += ["| Market | Why it stopped |", "|---|---|"]
        for m in stops:
            lines.append(
                f"| {m['collateral']}/{m['loan']} `{m['market_id'][:10]}` | "
                f"{', '.join(f'`{c}`' for c in m['stop_checks'])} |"
            )
    else:
        lines.append("None.")
    lines += [
        "",
        "## Limits",
        "",
        (
            "- One block per incident, not a daily run over its history: the documents of every "
            "day's block are not stored, and reading them needs an archive node."
        ),
        (
            "- The fork simulation is not part of this run: the stress recording covers one "
            "market. Its result on that market is in [check-move](check-move.md#the-deposit-simulated-on-a-fork)."
        ),
        (
            "- The rules were written after these incidents were known "
            "([backtest scoreboard](backtest-scoreboard.md)), so this is not an out-of-sample "
            "measure."
        ),
        (
            "- An `ask` is not counted as a warning in the stop rule: an agent that may ask a "
            "person still did not act alone, but the guard did not refuse."
        ),
        "",
    ]
    return "\n".join(lines)
