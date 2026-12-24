"""Queued vault changes: find them, make them on a fork, and say what they would do.

A MetaMorpho vault cannot raise a cap, lower its timelock, change its guardian or drop a
market with money in it at once: the change waits for the vault's timelock. That wait is
the depositors' time to leave, and it is only worth something if they hear about the
change while it is waiting.

For one vault at one block this module:

1. reads every queued change: ``pendingTimelock()``, ``pendingGuardian()``,
   ``pendingCap(id)`` of every market named by a ``SubmitCap`` event in the scan window or
   already in the withdraw queue, and ``config(id).removableAt`` of every market named by
   a ``SubmitMarketRemoval`` event;
2. on a fork of the block, moves time to when the change can run and runs it the way the
   chain would: anyone may call ``acceptCap``, ``acceptTimelock`` and ``acceptGuardian``;
   a removal is the curator's ``updateWithdrawQueue`` without the market;
3. reads the vault again on the fork with the same reader, and compares the two vault
   documents fact by fact;
4. turns each change into an alert with the time it can run and the simulated effect.

Nothing is sent anywhere but the fork. Vault V2 queues its changes differently
(``submit(bytes)`` and ``executableAt``) and is not read here yet.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal

from riskdesk.adapters.evm import EvmReader, Rpc, encode_args, keccak256, selector
from riskdesk.adapters.jsonrpc import CallReverted, RpcError
from riskdesk.adapters.morpho import MORPHO_BLUE, MorphoReader
from riskdesk.schema.market_config import Vault, VaultV2
from riskdesk.stress.fork import ForkEngine, calldata

QUEUED_VERSION = "1.0.0"

SUBMIT_CAP = "0x" + keccak256(b"SubmitCap(address,bytes32,uint256)").hex()
SUBMIT_REMOVAL = "0x" + keccak256(b"SubmitMarketRemoval(address,bytes32)").hex()
#: How far back the scan looks for ``SubmitCap`` and ``SubmitMarketRemoval``: 30 days of
#: 12-second blocks. A cap submitted earlier and never accepted is still found when its
#: market is in the withdraw queue; a new market's is not.
SCAN_BLOCKS = 30 * 24 * 3600 // 12
#: Who runs a public ``accept*`` on the fork: an address with no key anywhere.
ANYONE = "0x00000000000000000000000000000000000a6e47"
ZERO = "0x" + "00" * 20
MAX_UINT184 = 2**184 - 1
#: ``MarketParams``: loan token, collateral token, oracle, IRM, LLTV.
MARKET_PARAMS = ["address", "address", "address", "address", "uint256"]

Kind = Literal["cap", "timelock", "guardian", "removal"]


@dataclass(frozen=True)
class Queued:
    """One change waiting for the vault's timelock, as read at ``block``."""

    kind: Kind
    vault: str
    block: int
    #: When the change can run (Unix seconds). For a removal, when the curator may drop
    #: the market from the withdraw queue.
    valid_at: int
    current: str
    proposed: str
    market_id: str | None = None
    #: The view calls that showed the change, as ``signature(args) -> result``.
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Difference:
    """One fact of the vault document that the queued change would change."""

    label: str
    pointer: str
    before: str
    after: str


@dataclass(frozen=True)
class QueuedAlert:
    rule: str
    severity: str
    chain_id: int
    vault: str
    vault_name: str
    block: int
    kind: Kind
    executable_at: str
    message: str
    differences: tuple[Difference, ...]
    market_id: str | None = None
    #: High and medium findings of the market a cap would open, from its report.
    market_findings: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    #: The time of the block the change was read at: how old the alert is.
    observed_at: str = ""
    queued_version: str = QUEUED_VERSION

    @property
    def id(self) -> str:
        """The same queued change read at the same block has the same id on every run."""
        body = [
            self.rule,
            self.chain_id,
            self.vault,
            self.kind,
            self.market_id,
            self.block,
        ]
        body += [[d.label, d.before, d.after] for d in self.differences]
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id} | asdict(self)


@dataclass
class Result:
    chain_id: int
    vault: str
    block: int
    block_timestamp: int
    queued: list[Queued]
    alerts: list[QueuedAlert]
    engine: str
    #: Changes found but not simulated, with the reason.
    not_simulated: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "queued_version": QUEUED_VERSION,
            "chain_id": self.chain_id,
            "vault": self.vault,
            "block": self.block,
            "block_timestamp": self.block_timestamp,
            "engine": self.engine,
            "queued": [asdict(q) for q in self.queued],
            "alerts": [a.to_json() for a in self.alerts],
            "not_simulated": self.not_simulated,
        }


# ------------------------------------------------------------------------------- read


def _shown(signature: str, args: Sequence[object], values: Sequence[object] | None) -> str:
    inner = ", ".join(str(a) for a in args)
    answer = ", ".join(str(v) for v in values) if values is not None else "reverted"
    return f"{signature}({inner}) -> {answer}"


def _topic_id(log: dict[str, object]) -> str | None:
    topics = log.get("topics")
    if isinstance(topics, list) and len(topics) >= 3:
        return str(topics[2]).lower()
    return None


def read_queued(evm: EvmReader, vault: Vault, scan_blocks: int = SCAN_BLOCKS) -> list[Queued]:
    """Every change waiting on ``vault`` at the reader's block, oldest market first."""
    address = vault.address
    found: list[Queued] = []

    timelock = evm.call(address, "pendingTimelock()", ["uint192", "uint64"])
    if timelock.ok and timelock.values and int(str(timelock.values[1])):
        found.append(
            Queued(
                kind="timelock",
                vault=address,
                block=evm.block,
                valid_at=int(str(timelock.values[1])),
                current=str(vault.timelock_seconds.value),
                proposed=str(timelock.values[0]),
                evidence=(_shown("pendingTimelock", (), timelock.values),),
            )
        )
    guardian = evm.call(address, "pendingGuardian()", ["address", "uint64"])
    if guardian.ok and guardian.values and int(str(guardian.values[1])):
        found.append(
            Queued(
                kind="guardian",
                vault=address,
                block=evm.block,
                valid_at=int(str(guardian.values[1])),
                current=str(vault.guardian.value),
                proposed=str(guardian.values[0]).lower(),
                evidence=(_shown("pendingGuardian", (), guardian.values),),
            )
        )

    start = max(0, evm.block - scan_blocks)
    cap_logs = evm.logs_between(address, [SUBMIT_CAP], start, evm.block)
    removal_logs = evm.logs_between(address, [SUBMIT_REMOVAL], start, evm.block)
    queue = list(vault.withdraw_queue.value or [])
    candidates: list[str] = []
    for market_id in [*queue, *(_topic_id(log) for log in cap_logs)]:
        if market_id and market_id.lower() not in candidates:
            candidates.append(market_id.lower())
    for market_id in candidates:
        pending = evm.call(address, "pendingCap(bytes32)", ["uint192", "uint64"], [market_id])
        if not (pending.ok and pending.values and int(str(pending.values[1]))):
            continue
        config = evm.call(address, "config(bytes32)", ["uint184", "bool", "uint64"], [market_id])
        current = str(config.values[0]) if config.ok and config.values else "unknown"
        found.append(
            Queued(
                kind="cap",
                vault=address,
                block=evm.block,
                valid_at=int(str(pending.values[1])),
                current=current,
                proposed=str(pending.values[0]),
                market_id=market_id,
                evidence=(
                    _shown("pendingCap", (market_id,), pending.values),
                    _shown("config", (market_id,), config.values if config.ok else None),
                ),
            )
        )

    removals: list[str] = []
    for log in removal_logs:
        market_id = _topic_id(log)
        if market_id and market_id not in removals and market_id in queue:
            removals.append(market_id)
    for market_id in removals:
        config = evm.call(address, "config(bytes32)", ["uint184", "bool", "uint64"], [market_id])
        if not (config.ok and config.values and int(str(config.values[2]))):
            continue
        found.append(
            Queued(
                kind="removal",
                vault=address,
                block=evm.block,
                valid_at=int(str(config.values[2])),
                current="in the withdraw queue",
                proposed="removed from the withdraw queue",
                market_id=market_id,
                evidence=(_shown("config", (market_id,), config.values),),
            )
        )
    return found


# --------------------------------------------------------------------------- simulate


class ForkRpc:
    """The fork's current state as a JSON-RPC source, so the same readers run on it.

    Every ``eth_call`` answers from the fork's latest state whatever block tag it names,
    and ``eth_blockNumber`` answers the block the reader was given.
    """

    def __init__(self, fork: ForkEngine, chain_id: int) -> None:
        self._fork = fork
        self._chain_id = chain_id

    def call(self, method: str, params: list) -> object:
        if method == "eth_call":
            request = params[0]
            data = bytes.fromhex(str(request.get("data", "0x"))[2:])
            return "0x" + self._fork.call_data(str(request["to"]), data).hex()
        if method == "eth_chainId":
            return hex(self._chain_id)
        if method == "eth_blockNumber":
            return hex(self._fork.block)
        raise RpcError(f"{method}: the fork reader answers eth_call only")


def _apply(fork: ForkEngine, morpho: str, vault: Vault, change: Queued) -> None:
    """Make ``change`` on the fork, the way the chain allows it to run."""
    wait = change.valid_at - fork.timestamp()
    if wait > 0:
        fork.skip(wait + 1)
    if change.kind == "timelock":
        fork.send(ANYONE, vault.address, calldata("acceptTimelock()"), "acceptTimelock")
    elif change.kind == "guardian":
        fork.send(ANYONE, vault.address, calldata("acceptGuardian()"), "acceptGuardian")
    elif change.kind == "cap":
        assert change.market_id is not None
        params = fork.call(morpho, "idToMarketParams(bytes32)", MARKET_PARAMS, [change.market_id])
        fork.send(
            ANYONE,
            vault.address,
            selector("acceptCap((address,address,address,address,uint256))")
            + encode_args(MARKET_PARAMS, params),
            "acceptCap",
        )
    else:
        queue = list(vault.withdraw_queue.value or [])
        keep = [i for i, market_id in enumerate(queue) if market_id.lower() != change.market_id]
        curator = str(vault.curator.value)
        fork.set_eth(curator, 10**18)
        fork.send(curator, vault.address, _update_withdraw_queue(keep), "updateWithdrawQueue")


def _update_withdraw_queue(indexes: Sequence[int]) -> bytes:
    """``updateWithdrawQueue(uint256[])`` with one dynamic array argument."""
    head = (32).to_bytes(32, "big")
    body = len(indexes).to_bytes(32, "big") + b"".join(i.to_bytes(32, "big") for i in indexes)
    return selector("updateWithdrawQueue(uint256[])") + head + body


# ------------------------------------------------------------------------------- diff


def _allocation_facts(vault: Vault) -> dict[str, tuple[str, str]]:
    facts: dict[str, tuple[str, str]] = {}
    for i, allocation in enumerate(vault.allocations):
        short = allocation.market_id[:10]
        base = f"/allocations/{i}"
        facts[f"cap of {short}"] = (f"{base}/cap/value", str(allocation.cap.value))
        facts[f"supply in {short}"] = (
            f"{base}/supply_assets/value",
            str(allocation.supply_assets.value),
        )
    return facts


def vault_facts(vault: Vault) -> dict[str, tuple[str, str]]:
    """The facts of a vault document a queued change can move: label -> (pointer, value)."""
    facts = {
        "timelock (s)": ("/timelock_seconds/value", str(vault.timelock_seconds.value)),
        "guardian": ("/guardian/value", str(vault.guardian.value)),
        "total assets": ("/total_assets/value", str(vault.total_assets.value)),
        "supply queue": (
            "/supply_queue/value",
            ",".join(vault.supply_queue.value or []),
        ),
        "withdraw queue": (
            "/withdraw_queue/value",
            ",".join(vault.withdraw_queue.value or []),
        ),
    }
    return facts | _allocation_facts(vault)


def compare(before: Vault, after: Vault) -> list[Difference]:
    """Every fact that differs between the two documents, in a fixed order."""
    old, new = vault_facts(before), vault_facts(after)
    differences = []
    for label in [*old, *(k for k in new if k not in old)]:
        was = old.get(label, ("", "absent"))
        now = new.get(label, ("", "absent"))
        if was[1] != now[1]:
            differences.append(Difference(label, now[0] or was[0], was[1], now[1]))
    return differences


# ------------------------------------------------------------------------------ alert


def _when(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")


def _bps(part: int, whole: int) -> str:
    return f"{part * 10_000 / whole:.2f}" if whole else "0"


def reachable(vault: Vault) -> int:
    """What the markets in the withdraw queue hold for the vault: what it can pay out."""
    return sum(
        int(str(a.supply_assets.value))
        for a in vault.allocations
        if a.supply_assets.status == "ok" and a.supply_assets.value is not None
    )


def _findings(report: dict[str, Any] | None) -> tuple[str, ...]:
    if not report:
        return ()
    found = []
    for finding in report.get("findings", []):
        if finding.get("severity") in ("high", "medium"):
            found.append(f"{finding['severity']} {finding.get('rule')}")
    return tuple(found)


def alert_for(
    change: Queued,
    before: Vault,
    after: Vault,
    differences: list[Difference],
    market_report: dict[str, Any] | None,
) -> QueuedAlert:
    """What ``change`` would do, from the two vault documents."""
    name = str(before.name.value or before.address)
    when = _when(change.valid_at)
    findings = _findings(market_report)
    total_after = int(str(after.total_assets.value or 0))
    if change.kind == "cap":
        assert change.market_id is not None
        new_market = change.market_id not in (before.withdraw_queue.value or [])
        high = any(f.startswith("high ") for f in findings)
        severity = "high" if high else ("medium" if new_market else "low")
        opens = "opens a new market to" if new_market else "raises its cap on"
        cap = "no limit" if int(change.proposed) >= MAX_UINT184 else change.proposed
        message = (
            f"From {when}, anyone can accept a cap that {opens} {change.market_id}: the "
            f"allocator may then put up to {cap} base units of the vault's assets there "
            f"(now {change.current})."
        )
        if findings:
            message += " The market's report has: " + "; ".join(findings) + "."
        elif market_report is None:
            message += " The market has no report: its checks were not run."
    elif change.kind == "timelock":
        severity = "medium"
        message = (
            f"From {when}, anyone can lower the vault's timelock from {change.current} s to "
            f"{change.proposed} s: depositors would get that much warning of later changes."
        )
    elif change.kind == "guardian":
        severity = "high" if change.proposed == ZERO else "medium"
        message = (
            f"From {when}, anyone can make {change.proposed} the guardian, who can veto "
            f"queued changes (now {change.current})."
        )
        if change.proposed == ZERO:
            message += " With no guardian, nobody can veto a queued change."
    else:
        held_before, held_after = reachable(before), reachable(after)
        lost = max(0, held_before - held_after)
        severity = "high" if lost else "low"
        message = (
            f"From {when}, the curator can drop {change.market_id} from the withdraw queue. "
            f"On the fork, the markets left in the queue hold {held_after} base units of the "
            f"{held_before} the vault held"
        )
        message += (
            f": {_bps(lost, held_before)} bps of the depositors' money would no longer be "
            f"reachable. The vault then reports {total_after} in total assets"
            + (
                ", so its share price does not show the loss and the last to withdraw bear it."
                if total_after > held_after
                else "."
            )
            if lost
            else ": nothing held there is lost."
        )
    return QueuedAlert(
        rule=f"queued.{change.kind}",
        severity=severity,
        chain_id=before.chain_id,
        vault=before.address,
        vault_name=name,
        block=change.block,
        kind=change.kind,
        executable_at=when,
        message=message,
        differences=tuple(differences),
        market_id=change.market_id,
        market_findings=findings,
        evidence=change.evidence,
    )


def unsimulated(change: Queued, vault: Vault, reason: str) -> QueuedAlert:
    """The alert for a queued change the fork could not run: what is queued, no effect."""
    alert = alert_for(change, vault, vault, [], None)
    what = f"the {change.kind} change" + (f" on {change.market_id}" if change.market_id else "")
    return replace(
        alert,
        message=(
            f"From {alert.executable_at}, {what} can run: {change.current} becomes "
            f"{change.proposed}. The fork could not run it ({reason}), so its effect is "
            "not shown."
        ),
    )


# ------------------------------------------------------------------------------- run


def read_vault(evm: EvmReader, address: str) -> Vault:
    document = MorphoReader(evm).vault(address)
    if isinstance(document, VaultV2) or document.kind != "metamorpho":
        raise ValueError(f"{address} is not a MetaMorpho vault: queued changes are not read")
    return document


def queued_changes(
    upstream: Rpc,
    chain_id: int,
    block: int,
    vault_address: str,
    open_fork: Callable[[], Any],
    engine: str,
    market_report: Callable[[str], dict[str, Any] | None] = lambda _: None,
    scan_blocks: int = SCAN_BLOCKS,
) -> Result:
    """Read, simulate and explain every queued change of a MetaMorpho vault at ``block``.

    ``open_fork`` returns a context manager giving a ``ForkEngine`` of ``block``: each
    change runs from the same snapshot, alone, so each alert shows its own effect.
    """
    if chain_id not in MORPHO_BLUE:
        raise ValueError(f"no Morpho Blue deployment known for chain {chain_id}")
    evm = EvmReader(upstream, chain_id, block)
    before = read_vault(evm, vault_address.lower())
    queued = read_queued(evm, before, scan_blocks)
    stamp = evm.block_timestamp()
    alerts: list[QueuedAlert] = []
    skipped: list[str] = []
    if queued:
        with open_fork() as fork:
            base = fork.snapshot()
            for change in queued:
                try:
                    _apply(fork, MORPHO_BLUE[chain_id], before, change)
                except (RpcError, CallReverted) as exc:
                    reason = f"{change.kind} {change.market_id or ''}".strip() + f": {exc}"
                    skipped.append(reason)
                    fork.revert(base)
                    base = fork.snapshot()
                    # Still an alert: the change is queued even if the fork could not run it.
                    alerts.append(unsimulated(change, before, str(exc)))
                    continue
                after = read_vault(
                    EvmReader(ForkRpc(fork, chain_id), chain_id, block), before.address
                )
                fork.revert(base)
                base = fork.snapshot()
                report = (
                    market_report(change.market_id)
                    if change.kind == "cap" and change.market_id
                    else None
                )
                alerts.append(alert_for(change, before, after, compare(before, after), report))
    alerts = [replace(alert, observed_at=_when(stamp)) for alert in alerts]
    return Result(chain_id, before.address, block, stamp, queued, alerts, engine, skipped)


def render(result: Result) -> str:
    """The alerts as Markdown, for an issue or a page."""
    lines = [
        f"# Queued changes of {result.vault} at block {result.block}",
        "",
        f"{len(result.queued)} queued, {len(result.alerts)} simulated on {result.engine}.",
        "",
    ]
    for alert in result.alerts:
        lines += [f"## {alert.severity}: {alert.rule}", "", alert.message, ""]
        if alert.differences:
            lines += ["| fact | now | after the change |", "| --- | --- | --- |"]
            lines += [f"| {d.label} | `{d.before}` | `{d.after}` |" for d in alert.differences]
            lines.append("")
        lines += ["Read: " + "; ".join(f"`{e}`" for e in alert.evidence), ""]
    for reason in result.not_simulated:
        lines += [f"- Not simulated: {reason}"]
    return "\n".join(lines).rstrip() + "\n"
