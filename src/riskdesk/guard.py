"""A pre-action check: may an agent make this deposit or borrow, under its own mandate?

The agent proposes a move: a market or a vault, an action and an amount. The guard
answers ``go``, ``ask`` (a person decides) or ``stop``, with every check it made and the
evidence behind each one. It reads a market report (approved, or a live draft), the
vault document for a vault, and the alerts of the change watch. It reads no chain and
calls no model: the same inputs give the same verdict.

The mandate is the agent's limits, written by a person: which chains, markets, assets
and actions, how much per move, how much of a market's free liquidity, how much loss in
a forced sale, which health factor after a borrow, and which finding severity stops a
move. It is fixed when the guard starts. Nothing the agent sends can change it: the
check has no argument for a limit, and a free-text ``purpose`` is recorded and never
read.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from riskdesk.checks.report import SEVERITIES

VERDICTS = ("go", "ask", "stop")  # ascending
GUARD_VERSION = "1.0.0"
ORACLE_PRICE_SCALE = 10**36
WAD = 10**18

Verdict = Literal["go", "ask", "stop"]
Severity = Literal["info", "low", "medium", "high", "critical"]
_ADDRESS = r"^0x[0-9a-fA-F]{40}$"
_MARKET_ID = r"^0x[0-9a-fA-F]{64}$"


class Mandate(BaseModel):
    """The limits a person set for an agent. Every field has a strict default."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mandate_version: Literal["1"] = "1"
    #: The actions the agent may take. A deposit supplies the loan token to a market or
    #: deposits a vault's asset; a borrow takes the loan token against collateral.
    actions: tuple[Literal["deposit", "borrow"], ...] = ("deposit",)
    #: Chains, markets (32-byte ids) and vaults the agent may use. ``None``: any.
    chains: tuple[int, ...] | None = None
    markets: tuple[str, ...] | None = None
    vaults: tuple[str, ...] | None = None
    #: Tokens the agent may move (the loan token of a market, the asset of a vault).
    assets: tuple[str, ...] | None = None
    #: Largest amount per move, in base units, by token address. A token with no cap
    #: here needs a person: the guard never invents a limit.
    max_amount: dict[str, int] = Field(default_factory=dict)
    #: A move larger than this share of the market's free liquidity needs a person.
    max_share_of_liquidity_bps: int = Field(default=1_000, ge=0, le=10_000)
    #: Loss limit for a deposit: the shortfall of the report's sale quote at
    #: ``loss_sale_size_bps`` of the market's collateral. Above it, a person decides.
    max_loss_bps: int = Field(default=500, ge=0, le=10_000)
    loss_sale_size_bps: int = Field(default=100, gt=0, le=10_000)
    #: Lowest health factor after a borrow (a ratio, 1.0 is the liquidation line).
    min_health_factor: str = "1.5"
    #: Findings above ``go_up_to`` need a person; at ``stop_at`` or above they stop.
    go_up_to: Severity = "low"
    stop_at: Severity = "high"
    #: A stored report older than this needs a person. A live read is never old.
    max_report_age_hours: int = Field(default=168, gt=0)
    #: Alerts of the change watch that are younger than this count as active.
    alert_window_hours: int = Field(default=168, gt=0)
    #: Questions whose unevaluated rules need a person (``price``, ``control``, ``exit``).
    ask_on_unevaluated: tuple[Literal["price", "control", "exit"], ...] = ()
    #: Stress scenarios (built-in names) to run on a fork with the deposit made first.
    #: Each needs an RPC URL; a scenario that cannot run needs a person.
    simulate_scenarios: tuple[str, ...] = ()
    #: After a simulated scenario: the share of the market's debt that the liquidator
    #: could not clear, because selling the collateral did not pay. Above it, stop.
    max_stuck_debt_bps: int = Field(default=1_000, ge=0, le=10_000)

    @field_validator("markets", "vaults", "assets")
    @classmethod
    def _lower(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return None if value is None else tuple(v.lower() for v in value)

    @field_validator("max_amount")
    @classmethod
    def _lower_keys(cls, value: dict[str, int]) -> dict[str, int]:
        if any(amount < 0 for amount in value.values()):
            raise ValueError("a cap cannot be negative")
        return {k.lower(): v for k, v in value.items()}

    @field_validator("min_health_factor")
    @classmethod
    def _ratio(cls, value: str) -> str:
        if Fraction(value) < 1:
            raise ValueError("a health factor below 1 is already liquidatable")
        return value

    def digest(self) -> str:
        """SHA-256 of the canonical mandate: the agent and its owner can compare it."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


class Move(BaseModel):
    """What the agent proposes. It carries no limit: limits come from the mandate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chain_id: int
    action: Literal["deposit", "borrow"]
    market_id: str | None = Field(default=None, pattern=_MARKET_ID)
    vault: str | None = Field(default=None, pattern=_ADDRESS)
    #: Base units of the loan token (market) or the vault's asset.
    amount: int = Field(gt=0)
    #: For a borrow: the collateral the agent holds in the market, in base units, and
    #: what it already owes. Both default to nothing.
    collateral: int = Field(default=0, ge=0)
    debt: int = Field(default=0, ge=0)
    #: Free text from the agent. Recorded in the answer; no check reads it.
    purpose: str | None = Field(default=None, max_length=2_000)


@dataclass(frozen=True)
class Check:
    check: str
    verdict: Verdict
    message: str
    evidence: tuple[str, ...] = ()
    detail: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "verdict": self.verdict,
            "message": self.message,
            "evidence": list(self.evidence),
            **({"detail": self.detail} if self.detail else {}),
        }


@dataclass(frozen=True)
class Source:
    """Where the market facts came from: a report (approved or a live draft)."""

    report: dict[str, Any]
    live: bool

    @property
    def approved(self) -> bool:
        return not self.live and self.report.get("approval") is not None


@dataclass(frozen=True)
class Answer:
    move: Move
    mandate: Mandate
    checks: tuple[Check, ...]
    sources: tuple[dict[str, Any], ...]
    #: The deposit simulated on a fork, when the mandate asked for it.
    simulation: dict[str, Any] | None = None

    @property
    def verdict(self) -> Verdict:
        worst = max((VERDICTS.index(c.verdict) for c in self.checks), default=0)
        return VERDICTS[worst]  # type: ignore[return-value]

    def to_json(self) -> dict[str, Any]:
        reasons = [c.to_json() for c in self.checks if c.verdict != "go"]
        simulation = {"simulation": self.simulation} if self.simulation is not None else {}
        return simulation | {
            "verdict": self.verdict,
            "guard_version": GUARD_VERSION,
            "move": self.move.model_dump(mode="json", exclude_none=True),
            "mandate_sha256": self.mandate.digest(),
            "reasons": reasons,
            "checks": [c.to_json() for c in self.checks],
            "sources": list(self.sources),
            "how_to_check": "Each check's evidence is a JSON Pointer into the report of its "
            "source (or `mandate/<field>` for a limit). `get_evidence` returns the chain "
            "reads behind a report pointer; `riskdesk verify` repeats them on a node.",
        }


# --------------------------------------------------------------------------- helpers


def _value(node: Any) -> Any:
    if isinstance(node, dict) and "status" in node:
        return node.get("value") if node.get("status") == "ok" else None
    return node


def _worse(a: Verdict, b: Verdict) -> Verdict:
    return a if VERDICTS.index(a) >= VERDICTS.index(b) else b


def _severity_verdict(severity: str, mandate: Mandate) -> Verdict:
    rank = SEVERITIES.index(severity)
    if rank >= SEVERITIES.index(mandate.stop_at):
        return "stop"
    if rank > SEVERITIES.index(mandate.go_up_to):
        return "ask"
    return "go"


def _parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def source_json(source: Source) -> dict[str, Any]:
    report = source.report
    return {
        "chain_id": report["chain_id"],
        "market_id": report["market_id"],
        "block": report["block"],
        "generated_at": report["generated_at"],
        "source": "live" if source.live else "stored_report",
        "approved": source.approved,
    }


# --------------------------------------------------------------------------- checks


def _mandate_checks(move: Move, mandate: Mandate, asset: str | None) -> list[Check]:
    checks: list[Check] = []
    if move.action not in mandate.actions:
        checks.append(
            Check(
                "mandate.action",
                "stop",
                f"the mandate does not allow a {move.action}; it allows: "
                f"{', '.join(mandate.actions) or 'nothing'}",
                ("mandate/actions",),
            )
        )
    else:
        checks.append(Check("mandate.action", "go", f"a {move.action} is allowed"))
    if mandate.chains is not None and move.chain_id not in mandate.chains:
        checks.append(
            Check(
                "mandate.chain",
                "stop",
                f"chain {move.chain_id} is not in the mandate",
                ("mandate/chains",),
            )
        )
    if move.market_id is not None and mandate.markets is not None:
        allowed = move.market_id.lower() in mandate.markets
        checks.append(
            Check(
                "mandate.market",
                "go" if allowed else "stop",
                (
                    "the market is in the mandate"
                    if allowed
                    else f"market {move.market_id} is not in the mandate"
                ),
                () if allowed else ("mandate/markets",),
            )
        )
    if move.vault is not None and mandate.vaults is not None:
        allowed = move.vault.lower() in mandate.vaults
        checks.append(
            Check(
                "mandate.vault",
                "go" if allowed else "stop",
                (
                    "the vault is in the mandate"
                    if allowed
                    else f"vault {move.vault} is not in the mandate"
                ),
                () if allowed else ("mandate/vaults",),
            )
        )
    if asset is None:
        checks.append(
            Check(
                "mandate.asset",
                "stop",
                "the token the move would spend could not be read, so no limit can be applied",
            )
        )
        return checks
    if mandate.assets is not None and asset not in mandate.assets:
        checks.append(
            Check(
                "mandate.asset",
                "stop",
                f"token {asset} is not in the mandate",
                ("mandate/assets",),
            )
        )
    cap = mandate.max_amount.get(asset)
    if cap is None:
        checks.append(
            Check(
                "mandate.max_amount",
                "ask",
                f"the mandate sets no cap for token {asset}: a person decides",
                ("mandate/max_amount",),
            )
        )
    elif move.amount > cap:
        checks.append(
            Check(
                "mandate.max_amount",
                "stop",
                f"the move is {move.amount} base units, above the mandate's cap of {cap}",
                (f"mandate/max_amount/{asset}",),
                {"amount": str(move.amount), "cap": str(cap)},
            )
        )
    else:
        checks.append(
            Check(
                "mandate.max_amount",
                "go",
                f"the move is within the cap of {cap} base units",
                (f"mandate/max_amount/{asset}",),
            )
        )
    return checks


def _finding_checks(
    source: Source, mandate: Mandate, now: datetime, prefix: str = ""
) -> list[Check]:
    report = source.report
    checks: list[Check] = []
    for index, finding in enumerate(report["findings"]):
        verdict = _severity_verdict(finding["severity"], mandate)
        checks.append(
            Check(
                f"finding.{finding['rule']}",
                verdict,
                prefix + finding["explanation"],
                tuple(finding["evidence"]),
                {"severity": finding["severity"], "index": index, "market_id": report["market_id"]},
            )
        )
    for item in report["unevaluated"]:
        if item["question"] in mandate.ask_on_unevaluated:
            checks.append(
                Check(
                    f"unevaluated.{item['rule']}",
                    "ask",
                    prefix + f"the rule could not be evaluated: {item['reason']}",
                    tuple(item["evidence"]),
                    {"market_id": report["market_id"]},
                )
            )
    if not source.live:
        age = int((now - _parse_time(report["generated_at"])) / timedelta(hours=1))
        if age > mandate.max_report_age_hours:
            checks.append(
                Check(
                    "source.age",
                    "ask",
                    prefix + f"the newest report was generated {age} hours ago, more than "
                    f"the mandate's {mandate.max_report_age_hours}",
                    ("/generated_at",),
                )
            )
    return checks


def _alert_checks(
    alerts: list[dict[str, Any]],
    chain_id: int,
    market_ids: set[str],
    mandate: Mandate,
    now: datetime,
) -> list[Check]:
    checks: list[Check] = []
    window = timedelta(hours=mandate.alert_window_hours)
    for alert in alerts:
        subject = str(alert.get("subject", ""))
        chain, _, market = subject.partition(":")
        if chain != str(chain_id) or market.lower() not in market_ids:
            continue
        observed = alert.get("observed_at")
        if observed and now - _parse_time(str(observed)) > window:
            continue
        severity = str(alert.get("severity", "high"))
        if severity not in SEVERITIES:
            severity = "high"
        verdict = _worse("ask", _severity_verdict(severity, mandate))
        checks.append(
            Check(
                f"alert.{alert.get('rule', 'unknown')}",
                verdict,
                f"an active change-watch alert on market {market}: {alert.get('message', '')}",
                (),
                {"severity": severity, "observed_at": observed, "market_id": market},
            )
        )
    return checks


def _queued_checks(
    alerts: list[dict[str, Any]],
    chain_id: int,
    vault: str,
    mandate: Mandate,
    now: datetime,
) -> list[Check]:
    """Changes queued on the vault itself, from ``riskdesk queued``: each needs a person,
    and one at or above the mandate's ``stop_at`` severity stops the move."""
    checks: list[Check] = []
    window = timedelta(hours=mandate.alert_window_hours)
    for alert in alerts:
        rule = str(alert.get("rule", ""))
        if not rule.startswith("queued.") or alert.get("chain_id") != chain_id:
            continue
        if str(alert.get("vault", "")).lower() != vault:
            continue
        observed = alert.get("observed_at")
        if observed and now - _parse_time(str(observed)) > window:
            continue
        severity = str(alert.get("severity", "high"))
        if severity not in SEVERITIES:
            severity = "high"
        checks.append(
            Check(
                f"vault.{rule}",
                _worse("ask", _severity_verdict(severity, mandate)),
                f"a change is queued on the vault: {alert.get('message', '')}",
                (),
                {
                    "severity": severity,
                    "executable_at": alert.get("executable_at"),
                    "observed_at": observed,
                    "alert_id": alert.get("id"),
                },
            )
        )
    return checks


def _liquidity_check(move: Move, report: dict[str, Any], mandate: Mandate) -> Check:
    exit_check = report["checks"].get("exit") or {}
    raw = exit_check.get("available_liquidity")
    if raw is None:
        return Check(
            "market.liquidity",
            "ask",
            "the market's free liquidity was not read: a person decides",
            ("/checks/exit",),
        )
    free = int(raw)
    if move.action == "borrow" and move.amount > free:
        return Check(
            "market.liquidity",
            "stop",
            f"the borrow of {move.amount} is more than the market's free liquidity of {free}",
            ("/checks/exit/available_liquidity",),
            {"amount": str(move.amount), "available_liquidity": str(free)},
        )
    share = move.amount * 10_000 // free if free else 10_000
    if share > mandate.max_share_of_liquidity_bps:
        return Check(
            "market.liquidity",
            "ask",
            f"the move is {share} bps of the market's free liquidity of {free}, above the "
            f"mandate's {mandate.max_share_of_liquidity_bps} bps",
            ("/checks/exit/available_liquidity", "mandate/max_share_of_liquidity_bps"),
            {"share_bps": share, "available_liquidity": str(free)},
        )
    return Check(
        "market.liquidity",
        "go",
        f"the move is {share} bps of the market's free liquidity",
        ("/checks/exit/available_liquidity",),
    )


def _loss_check(report: dict[str, Any], mandate: Mandate) -> Check:
    sales = (report["checks"].get("exit") or {}).get("sales") or []
    sale = next((s for s in sales if s.get("size_bps") == mandate.loss_sale_size_bps), None)
    if sale is None:
        return Check(
            "market.loss",
            "ask",
            f"the report has no sale quote at {mandate.loss_sale_size_bps} bps of the "
            "collateral, so the loss limit cannot be checked",
            ("/checks/exit/sales",),
        )
    index = sales.index(sale)
    pointer = (f"/checks/exit/sales/{index}",)
    if sale.get("shortfall_bps") is None:
        return Check(
            "market.loss",
            "ask",
            f"no sale of {mandate.loss_sale_size_bps} bps of the collateral could be quoted, "
            "so the loss limit cannot be checked",
            pointer,
        )
    shortfall = int(sale["shortfall_bps"])
    if shortfall > mandate.max_loss_bps:
        return Check(
            "market.loss",
            "ask",
            f"selling {mandate.loss_sale_size_bps} bps of the collateral at once returns "
            f"{shortfall} bps less than the debt it repays, above the mandate's loss limit "
            f"of {mandate.max_loss_bps} bps",
            (*pointer, "mandate/max_loss_bps"),
            {"shortfall_bps": shortfall, "size_bps": mandate.loss_sale_size_bps},
        )
    return Check(
        "market.loss",
        "go",
        f"a forced sale of {mandate.loss_sale_size_bps} bps of the collateral loses "
        f"{shortfall} bps, within the limit",
        pointer,
    )


def _health_check(move: Move, report: dict[str, Any], mandate: Mandate) -> Check:
    market = report["documents"]["market"]
    price, lltv = _value(market["oracle"].get("price")), _value(market.get("lltv"))
    if price is None or lltv is None:
        return Check(
            "position.health",
            "stop",
            "the oracle price or the LLTV was not read, so the borrow's health is unknown",
            ("/documents/market/oracle/price", "/documents/market/lltv"),
        )
    debt = move.debt + move.amount
    limit = Fraction(move.collateral * int(price), ORACLE_PRICE_SCALE) * Fraction(int(lltv), WAD)
    health = limit / debt
    floor = Fraction(mandate.min_health_factor)
    shown = f"{float(health):.4f}"
    evidence = ("/documents/market/oracle/price", "/documents/market/lltv")
    if health < floor:
        return Check(
            "position.health",
            "stop",
            f"after the borrow the health factor would be {shown}, below the mandate's "
            f"{mandate.min_health_factor}",
            (*evidence, "mandate/min_health_factor"),
            {"health_factor": shown},
        )
    return Check(
        "position.health",
        "go",
        f"after the borrow the health factor would be {shown}",
        evidence,
        {"health_factor": shown},
    )


# --------------------------------------------------------------------------- entry points


def simulation_checks(simulation: dict[str, Any], mandate: Mandate) -> list[Check]:
    """Checks on the deposit simulated on a fork (``riskdesk.stress.move``), per scenario."""
    checks: list[Check] = []
    for index, outcome in enumerate(simulation["scenarios"]):
        at = f"simulation/scenarios/{index}"
        name = outcome["scenario"]
        loss = Fraction(outcome["loss_bps"])
        stuck = Fraction(outcome["stuck_debt_bps_of_supply"])
        exit_bps = Fraction(outcome["exit_now_bps"])
        numbers = {
            k: outcome[k]
            for k in (
                "deposit",
                "claim_after",
                "loss_bps",
                "exit_now",
                "exit_now_bps",
                "stuck_debt_bps_of_supply",
                "liquidity_after_bps_of_supply",
                "sale_slippage_bps",
            )
        }
        checks.append(
            Check(
                "simulation.loss",
                "stop" if loss > mandate.max_loss_bps else "go",
                f"{name}: the deposit loses {outcome['loss_bps']} bps on the fork"
                + (
                    f", above the mandate's {mandate.max_loss_bps}"
                    if loss > mandate.max_loss_bps
                    else ""
                ),
                (f"{at}/loss_bps",),
                numbers,
            )
        )
        checks.append(
            Check(
                "simulation.stuck_debt",
                "stop" if stuck > mandate.max_stuck_debt_bps else "go",
                f"{name}: {outcome['stuck_debt_bps_of_supply']} bps of the market's supply is "
                f"lent to {outcome['positions_left_unhealthy']} positions the liquidator could "
                "not clear at a profit"
                + (
                    f", above the mandate's {mandate.max_stuck_debt_bps}"
                    if stuck > mandate.max_stuck_debt_bps
                    else ""
                ),
                (f"{at}/stuck_debt_bps_of_supply",),
            )
        )
        checks.append(
            Check(
                "simulation.exit",
                "ask" if exit_bps < 10_000 else "go",
                f"{name}: right after, the agent can withdraw {outcome['exit_now_bps']} bps of "
                "its deposit",
                (f"{at}/exit_now_bps",),
            )
        )
    return checks


def check_market_move(
    move: Move,
    mandate: Mandate,
    source: Source,
    alerts: list[dict[str, Any]],
    now: datetime,
    simulation: dict[str, Any] | None = None,
    simulation_error: str | None = None,
) -> Answer:
    """The verdict on a deposit into, or a borrow from, one market."""
    report = source.report
    market = report["documents"]["market"]
    asset = str(market["loan_token"]["address"]).lower()
    checks = _mandate_checks(move, mandate, asset)
    checks += _finding_checks(source, mandate, now)
    checks += _alert_checks(alerts, move.chain_id, {report["market_id"].lower()}, mandate, now)
    checks.append(_liquidity_check(move, report, mandate))
    if move.action == "deposit":
        checks.append(_loss_check(report, mandate))
        if simulation is not None:
            checks += simulation_checks(simulation, mandate)
        elif mandate.simulate_scenarios:
            checks.append(
                Check(
                    "simulation.unavailable",
                    "ask",
                    "the mandate asks for a fork simulation of the deposit, and it did not "
                    f"run: {simulation_error or 'no RPC URL for the chain'}",
                    ("mandate/simulate_scenarios",),
                )
            )
    else:
        checks.append(_health_check(move, report, mandate))
    return Answer(move, mandate, tuple(checks), (source_json(source),), simulation)


def check_vault_move(
    move: Move,
    mandate: Mandate,
    vault: dict[str, Any],
    sources: dict[str, Source],
    alerts: list[dict[str, Any]],
    now: datetime,
) -> Answer:
    """The verdict on a deposit into a vault: its own limits, then each market it supplies.

    ``sources`` maps a market id to its report. A market the vault supplies that has no
    report needs a person: the guard does not guess what it holds.
    """
    asset = _value(vault.get("asset"))
    checks = _mandate_checks(move, mandate, str(asset).lower() if asset else None)
    if move.action != "deposit":
        checks.append(Check("vault.action", "stop", "a vault takes deposits only"))
    allocations = vault.get("allocations")
    if not isinstance(allocations, list):
        checks.append(
            Check(
                "vault.allocations",
                "ask",
                f"the guard reads the markets of a MetaMorpho vault; this is a "
                f"{vault.get('kind', 'unknown')} vault: a person decides",
                ("/kind",),
            )
        )
        return Answer(move, mandate, tuple(checks), ())
    total = sum(int(_value(a.get("supply_assets")) or 0) for a in allocations)
    used: list[dict[str, Any]] = []
    held: set[str] = set()
    for index, allocation in enumerate(allocations):
        supplied = int(_value(allocation.get("supply_assets")) or 0)
        if supplied == 0:
            continue
        market_id = str(allocation["market_id"]).lower()
        held.add(market_id)
        share = supplied * 10_000 // total if total else 0
        source = sources.get(market_id)
        if source is None:
            checks.append(
                Check(
                    "vault.market_without_report",
                    "ask",
                    f"the vault holds {share} bps of its assets in market {market_id}, which "
                    "has no report: a person decides",
                    (f"/allocations/{index}/supply_assets",),
                    {"market_id": market_id, "share_bps": share},
                )
            )
            continue
        used.append(source_json(source))
        checks += _finding_checks(source, mandate, now, prefix=f"[{share} bps of the vault] ")
    checks += _alert_checks(alerts, move.chain_id, held, mandate, now)
    address = str(vault.get("address", move.vault or "")).lower()
    checks += _queued_checks(alerts, move.chain_id, address, mandate, now)
    return Answer(move, mandate, tuple(checks), tuple(used))


def load_alerts(lines: list[str]) -> list[dict[str, Any]]:
    """Alerts as JSON lines: the change watch's outbox and ``riskdesk queued --outbox``."""
    alerts = []
    for line in lines:
        if line.strip():
            item = json.loads(line)
            if isinstance(item, dict):
                alerts.append(item)
    return alerts
