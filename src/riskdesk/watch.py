"""The change watch: notice when a market changed between two reports.

A snapshot is a market report, kept unchanged under ``<chain>/<market id>/<block>.json``.
The watch reads a fixed list of facts from two snapshots of one market (the oracle, the
feeds, the token code, who holds each role, the amounts supplied and borrowed, the
findings), compares them fact by fact and groups the differences into alerts, one per kind
of change.

Nothing here reads a chain. The facts are the ones the readers already wrote, each still
carrying its evidence in the snapshot, and an alert names the JSON Pointer of every fact it
compared in both snapshots.

Snapshots are append-only: a snapshot that exists is never rewritten. Alerts are sent once:
the ledger beside the snapshots records every alert, sent or not, and an alert already in
it is not sent again.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from riskdesk.checks.report import SEVERITIES
from riskdesk.domain.models import Evidence, Finding, Severity
from riskdesk.domain.ports import Notifier

#: A supply or borrow amount that moved by more than this fraction is reported.
MOVE_FRACTION = 0.25


class NotAReport(ValueError):
    """The file is not a market report, so it cannot be a snapshot."""


@dataclass(frozen=True)
class Kind:
    """One kind of change: the alert's rule id, its severity and what the change means."""

    rule: str
    severity: str
    means: str


ORACLE = Kind(
    "watch.oracle_replaced",
    "high",
    "The price the market uses now comes from a different contract or a different setup.",
)
FEED = Kind(
    "watch.feed_replaced",
    "high",
    "The oracle now reads a different feed, or a feed answers from a different aggregator.",
)
IMPLEMENTATION = Kind(
    "watch.implementation_upgraded",
    "high",
    "The token now runs different code.",
)
ROLE = Kind(
    "watch.role_holder_changed",
    "high",
    "A different account, or a different signer set, can now use this power.",
)
PAUSED = Kind(
    "watch.token_paused",
    "high",
    "A paused token cannot be transferred, which can stop a liquidation.",
)
BACKING = Kind(
    "watch.backing_changed",
    "medium",
    "What the collateral converts into, or the bridges it names, is different.",
)
FEE = Kind("watch.fee_changed", "medium", "The market takes a different share of interest.")
SUPPLY = Kind("watch.supply_moved", "medium", "Lenders added or withdrew a large share.")
BORROW = Kind("watch.borrow_moved", "medium", "Borrowers took or repaid a large share.")
TOKEN_SUPPLY = Kind(
    "watch.token_supply_moved",
    "medium",
    "A large share of the collateral token was minted or burned.",
)
MISSING = Kind(
    "watch.document_missing",
    "high",
    "A document the earlier report had was not read this time, so its checks did not run.",
)
UNREAD = Kind(
    "watch.read_failed",
    "medium",
    "A value the earlier report read could not be read this time.",
)
APPEARED = "watch.finding_appeared"
CLEARED = "watch.finding_cleared"
RUN_FAILED = "watch.run_failed"

_DOCUMENTS = ("control", "backing", "supply", "quote")


@dataclass(frozen=True)
class Fact:
    """One watched value of a snapshot and where it is in the report."""

    kind: Kind
    label: str
    pointer: str
    value: Any
    #: True for an amount, compared as a fraction instead of for equality.
    amount: bool = False


@dataclass(frozen=True)
class Change:
    label: str
    pointer: str
    before: str
    after: str


@dataclass(frozen=True)
class Alert:
    """Every change of one kind on one market, between two snapshots."""

    rule: str
    severity: str
    chain_id: int
    market_id: str
    market: str
    message: str
    changes: tuple[Change, ...]
    previous_block: int
    current_block: int
    previous_snapshot: str = ""
    current_snapshot: str = ""

    @property
    def id(self) -> str:
        """The same change between the same two snapshots has the same id on every run."""
        body = [self.rule, self.chain_id, self.market_id, self.previous_block, self.current_block]
        body += [[c.label, c.before, c.after] for c in self.changes]
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id} | asdict(self)

    def to_finding(self, now: datetime) -> Finding:
        evidence = []
        for change in self.changes:
            call = f"report {change.pointer}"
            evidence.append(Evidence(self.market_id, call, change.before, self.previous_block))
            evidence.append(Evidence(self.market_id, call, change.after, self.current_block))
        return Finding(
            rule=self.rule,
            severity=Severity(self.severity),
            subject=f"{self.chain_id}:{self.market_id}",
            message=self.message,
            evidence=tuple(evidence),
            observed_at=now,
        )


def _value(node: Any) -> Any:
    """The value of a read field, or ``None`` when the read did not answer."""
    if isinstance(node, dict) and "status" in node:
        return node.get("value") if node.get("status") == "ok" else None
    return node


def _token_facts(token: dict[str, Any], side: str, at: str) -> list[Fact]:
    proxy = token.get("proxy") or {}
    facts = [
        Fact(
            IMPLEMENTATION, f"{side} code hash", f"{at}/code_hash", _value(token.get("code_hash"))
        ),
        Fact(ROLE, f"{side} owner", f"{at}/owner", _value(token.get("owner"))),
        Fact(PAUSED, f"{side} paused", f"{at}/paused", _value(token.get("paused"))),
    ]
    if proxy:
        facts += [
            Fact(
                IMPLEMENTATION,
                f"{side} implementation",
                f"{at}/proxy/implementation",
                _value(proxy.get("implementation")),
            ),
            Fact(ROLE, f"{side} proxy admin", f"{at}/proxy/admin", _value(proxy.get("admin"))),
        ]
    return facts


def _account(account: dict[str, Any] | None) -> dict[str, Any] | None:
    if not account:
        return None
    return {
        "address": account.get("address"),
        "kind": account.get("kind"),
        "threshold": account.get("threshold"),
        "owners": sorted(account.get("owners") or []) or None,
        "delay_seconds": account.get("delay_seconds"),
        "controlled_by": _account(account.get("controlled_by")),
    }


def facts(report: dict[str, Any]) -> dict[str, Fact]:
    """The watched facts of a report, by a label that does not depend on list positions."""
    documents = report["documents"]
    market, at = documents["market"], "/documents/market"
    oracle = market["oracle"]
    found = [
        Fact(ORACLE, "oracle address", f"{at}/oracle/address", oracle.get("address")),
        Fact(ORACLE, "oracle code hash", f"{at}/oracle/code_hash", _value(oracle.get("code_hash"))),
        Fact(ORACLE, "oracle kind", f"{at}/oracle/kind", oracle.get("kind")),
        Fact(ORACLE, "fixed price", f"{at}/oracle/fixed_price", _value(oracle.get("fixed_price"))),
        Fact(
            ORACLE,
            "oracle vaults",
            f"{at}/oracle/vaults",
            sorted(str(v.get("address")) for v in oracle.get("vaults") or []),
        ),
        Fact(FEE, "market fee", f"{at}/state/fee", _value(market["state"].get("fee"))),
        Fact(
            SUPPLY,
            "supplied",
            f"{at}/state/total_supply_assets",
            _value(market["state"].get("total_supply_assets")),
            amount=True,
        ),
        Fact(
            BORROW,
            "borrowed",
            f"{at}/state/total_borrow_assets",
            _value(market["state"].get("total_borrow_assets")),
            amount=True,
        ),
    ]
    for index, feed in enumerate(oracle.get("feeds") or []):
        role, where = feed.get("role"), f"{at}/oracle/feeds/{index}"
        found.append(Fact(FEED, f"feed {role}", f"{where}/address", feed.get("address")))
        found.append(
            Fact(
                FEED, f"aggregator of {role}", f"{where}/aggregator", _value(feed.get("aggregator"))
            )
        )
    found += _token_facts(market["collateral_token"], "collateral", f"{at}/collateral_token")
    found += _token_facts(market["loan_token"], "loan token", f"{at}/loan_token")

    control = documents.get("control")
    if control:
        holders: dict[str, list[tuple[int, Any]]] = {}
        for index, controller in enumerate(control.get("controllers") or []):
            on = f" on {controller['on']}" if controller.get("on") else ""
            name = f"{controller.get('role')} ({controller.get('power')}){on}"
            holders.setdefault(name, []).append((index, _account(controller.get("account"))))
        for name, held in holders.items():
            accounts = sorted((a for _, a in held), key=lambda a: json.dumps(a, sort_keys=True))
            pointer = f"/documents/control/controllers/{held[0][0]}/account"
            found.append(Fact(ROLE, f"holder of {name}", pointer, accounts))
    backing = documents.get("backing")
    if backing:
        layers = [
            {
                "address": layer.get("address"),
                "kind": layer.get("kind"),
                "underlying": layer.get("underlying"),
                "bridges": sorted(
                    json.dumps(b, sort_keys=True) for b in layer.get("bridges") or []
                ),
            }
            for layer in backing.get("layers") or []
        ]
        found.append(Fact(BACKING, "backing layers", "/documents/backing/layers", layers))
    supply = documents.get("supply")
    if supply:
        found.append(
            Fact(
                TOKEN_SUPPLY,
                "collateral total supply",
                "/documents/supply/total_supply",
                _value(supply.get("total_supply")),
                amount=True,
            )
        )
    return {fact.label: fact for fact in found}


def _show(value: Any) -> str:
    if value is None:
        return "not read"
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def _moved(before: Any, after: Any) -> float | None:
    """The change of an amount as a fraction of its earlier value, or ``None``."""
    try:
        old, new = int(before), int(after)
    except (TypeError, ValueError):
        return None
    if old == 0:
        return None if new == 0 else float("inf")
    return (new - old) / old


def _title(report: dict[str, Any]) -> str:
    return f"{report.get('collateral') or '?'} / {report.get('loan') or '?'}"


def _findings(report: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(f["rule"], f["subject"]): f for f in report.get("findings") or []}


def compare(
    old: dict[str, Any], new: dict[str, Any], move_fraction: float = MOVE_FRACTION
) -> list[Alert]:
    """Every alert the difference between two reports of one market gives, highest first."""
    if (old["chain_id"], old["market_id"]) != (new["chain_id"], new["market_id"]):
        raise ValueError("the two reports are not of the same market")
    title = _title(new)
    span = f"between block {old['block']} and block {new['block']}"

    def alert(rule: str, severity: str, message: str, changes: list[Change]) -> Alert:
        return Alert(
            rule=rule,
            severity=severity,
            chain_id=new["chain_id"],
            market_id=new["market_id"],
            market=title,
            message=f"{title}: {message}",
            changes=tuple(changes),
            previous_block=old["block"],
            current_block=new["block"],
        )

    grouped: dict[str, tuple[Kind, list[Change], list[str]]] = {}

    def note(kind: Kind, change: Change, said: str) -> None:
        _, changes, sentences = grouped.setdefault(kind.rule, (kind, [], []))
        changes.append(change)
        sentences.append(said)

    before, after = facts(old), facts(new)
    for label in sorted(before.keys() | after.keys()):
        was, now = before.get(label), after.get(label)
        fact = now or was
        assert fact is not None
        a, b = (was.value if was else None), (now.value if now else None)
        if a == b:
            continue
        change = Change(label, fact.pointer, _show(a), _show(b))
        if a is not None and b is None:
            note(UNREAD, change, f"{label} was {_show(a)} and was not read")
        elif fact.amount:
            moved = _moved(a, b)
            if moved is not None and abs(moved) > move_fraction:
                note(fact.kind, change, f"{label} moved by {moved:+.1%}, from {a} to {b}")
        elif a is None:
            continue  # read for the first time: nothing to compare with
        else:
            note(fact.kind, change, f"{label} changed from {_show(a)} to {_show(b)}")

    alerts = [
        alert(kind.rule, kind.severity, f"{'; '.join(said)} {span}. {kind.means}", changes)
        for kind, changes, said in grouped.values()
    ]
    gone = [
        name
        for name in (*_DOCUMENTS, *sorted(old["documents"].get("histories") or {}))
        if (
            (old["documents"].get(name) and not new["documents"].get(name))
            if name in _DOCUMENTS
            else name not in (new["documents"].get("histories") or {})
        )
    ]
    if gone:
        changes = [Change(name, f"/documents/{name}", "read", "not read") for name in gone]
        listed = ", ".join(gone)
        alerts.append(
            alert(
                MISSING.rule,
                MISSING.severity,
                f"not read {span}: {listed}. {MISSING.means}",
                changes,
            )
        )

    were, are = _findings(old), _findings(new)
    for key in sorted(are.keys() - were.keys()):
        finding = are[key]
        pointer = (finding.get("evidence") or ["/findings"])[0]
        change = Change(f"{key[0]} on {key[1]}", pointer, "no finding", finding["severity"])
        text = f"a new finding {span}: {key[0]} ({finding['severity']}). {finding['explanation']}"
        alerts.append(alert(APPEARED, finding["severity"], text, [change]))
    for key in sorted(were.keys() - are.keys()):
        finding = were[key]
        change = Change(f"{key[0]} on {key[1]}", "/findings", finding["severity"], "no finding")
        text = f"a finding is gone {span}: {key[0]} on {key[1]} ({finding['severity']} before)."
        alerts.append(alert(CLEARED, "info", text, [change]))
    for key in sorted(were.keys() & are.keys()):
        a, b = were[key]["severity"], are[key]["severity"]
        if a != b:
            change = Change(f"{key[0]} on {key[1]}", "/findings", a, b)
            text = f"a finding changed severity {span}: {key[0]} on {key[1]}, from {a} to {b}."
            alerts.append(alert(APPEARED, b, text, [change]))
    alerts.sort(key=lambda a: (-SEVERITIES.index(a.severity), a.rule, a.changes[0].label))
    return alerts


class SnapshotStore:
    """Reports kept by chain, market and block, never rewritten, with the alert ledger."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    def path(self, chain_id: int, market_id: str, block: int) -> Path:
        return self.directory / str(chain_id) / market_id.lower() / f"{block}.json"

    def blocks(self, chain_id: int, market_id: str) -> list[int]:
        folder = self.directory / str(chain_id) / market_id.lower()
        return sorted(int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit())

    def add(self, text: str, report: dict[str, Any]) -> Path:
        """Keep ``text`` as the snapshot of its market and block. A different one is refused."""
        path = self.path(report["chain_id"], report["market_id"], report["block"])
        if path.exists():
            if json.loads(path.read_text()) != report:
                raise FileExistsError(
                    f"{path} already holds a different snapshot of block {report['block']}: "
                    "snapshots are append-only"
                )
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def previous(self, chain_id: int, market_id: str, block: int) -> Path | None:
        earlier = [b for b in self.blocks(chain_id, market_id) if b < block]
        return self.path(chain_id, market_id, earlier[-1]) if earlier else None

    @property
    def _ledger(self) -> Path:
        return self.directory / "alerts.jsonl"

    def ledger(self) -> list[dict[str, Any]]:
        if not self._ledger.exists():
            return []
        return [json.loads(line) for line in self._ledger.read_text().splitlines() if line]

    def log(self, alert: Alert, sent: bool, now: datetime) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        row = alert.to_json() | {"sent": sent, "logged_at": now.isoformat()}
        with self._ledger.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, sort_keys=True) + "\n")


@dataclass
class RunResult:
    #: Sent in this run.
    alerts: list[Alert] = field(default_factory=list)
    #: Under the severity floor: recorded in the ledger, not sent.
    below_floor: list[Alert] = field(default_factory=list)
    #: Already in the ledger from an earlier run: not sent again.
    repeated: list[Alert] = field(default_factory=list)
    #: Markets with no earlier snapshot: ``(chain id, market id)``.
    first: list[tuple[int, str]] = field(default_factory=list)
    snapshots: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "snapshots": self.snapshots,
            "first_snapshot_of": [{"chain_id": c, "market_id": m} for c, m in self.first],
            "alerts": [a.to_json() for a in self.alerts],
            "below_floor": [a.to_json() for a in self.below_floor],
            "already_sent": [a.to_json() for a in self.repeated],
        }


def issue_text(alert: Alert, snapshots_url: str = "") -> tuple[str, str]:
    """A title and a Markdown body for one alert, for a tracker.

    The title holds no text read from the chain. In the body such text stays inside code
    blocks, so a token name cannot add a link or a mention.
    """
    fence = "`" * 3

    def code(text: str) -> str:
        return "`" + text.replace("`", "'") + "`"

    title = (
        f"Change watch: {alert.rule} on {alert.market_id[:10]} "
        f"(chain {alert.chain_id}, block {alert.current_block})"
    )
    lines = [
        f"**Severity:** {alert.severity}",
        f"**Market:** `{alert.market_id}` on chain {alert.chain_id}",
        f"**Compared:** block {alert.previous_block} and block {alert.current_block}",
        "",
        f"{fence}text",
        alert.message.replace(fence, "'''"),
        fence,
        "",
        "| What | Before | After |",
        "|---|---|---|",
    ]
    for change in alert.changes:
        cells = (change.label, change.before, change.after)
        lines.append("| " + " | ".join(code(c.replace("|", "/")) for c in cells) + " |")
    if snapshots_url:
        where = f"{snapshots_url.rstrip('/')}/{alert.chain_id}/{alert.market_id}"
        lines += [
            "",
            (
                f"Snapshots: [before]({where}/{alert.previous_block}.json), "
                f"[after]({where}/{alert.current_block}.json)."
            ),
        ]
    lines += ["", f"Alert id `{alert.id}`. Opened by the scheduled change watch."]
    return title, "\n".join(lines) + "\n"


def load(path: Path) -> tuple[str, dict[str, Any]]:
    """The text and content of a report file. Raises ``NotAReport`` for anything else."""
    try:
        text = path.read_text()
        report = json.loads(text)
    except (OSError, ValueError) as exc:
        raise NotAReport(f"{path} is not a JSON document: {exc}") from exc
    needed = ("chain_id", "market_id", "block", "documents", "findings")
    if not isinstance(report, dict) or report.get("kind") != "market_report":
        raise NotAReport(f"{path} is not a market report")
    if any(key not in report for key in needed) or "market" not in (report["documents"] or {}):
        raise NotAReport(f"{path} is a market report with no {' or '.join(needed)}")
    return text, report


def run(
    paths: Sequence[Path],
    store: SnapshotStore,
    notifiers: Iterable[Notifier],
    now: datetime,
    floor: str = "medium",
    move_fraction: float = MOVE_FRACTION,
) -> RunResult:
    """Keep each report as a snapshot, compare it with the one before, send what is new."""
    notifiers = list(notifiers)
    loaded = [load(Path(path)) for path in paths]  # every file is read before anything is kept
    result = RunResult()
    seen = {row["id"] for row in store.ledger()}
    for text, report in loaded:
        current = store.add(text, report)
        result.snapshots.append(str(current))
        previous = store.previous(report["chain_id"], report["market_id"], report["block"])
        if previous is None:
            result.first.append((report["chain_id"], report["market_id"]))
            continue
        for found in compare(json.loads(previous.read_text()), report, move_fraction):
            alert = replace(found, previous_snapshot=str(previous), current_snapshot=str(current))
            if alert.id in seen:
                result.repeated.append(alert)
                continue
            seen.add(alert.id)
            if SEVERITIES.index(alert.severity) < SEVERITIES.index(floor):
                store.log(alert, False, now)
                result.below_floor.append(alert)
                continue
            for notifier in notifiers:
                notifier.send([alert.to_finding(now)])
            store.log(alert, True, now)
            result.alerts.append(alert)
    return result


def failure(reason: str, now: datetime) -> Finding:
    """What is sent when a run could not finish: silence must never mean nothing changed."""
    return Finding(
        rule=RUN_FAILED,
        severity=Severity.HIGH,
        subject="change watch",
        message=f"The change watch did not finish, so nothing was compared: {reason}",
        observed_at=now,
    )
