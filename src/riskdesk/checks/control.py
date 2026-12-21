"""Collateral control check: who can change the token a market lends against?

``check_control`` takes a market configuration document and the ``TokenControl`` document
of its collateral token (read once and cached) and returns a report. Pure and offline: it
reads nothing but the documents it is given.

Each power over the token (upgrade its code, administer it, mint, freeze) is followed to
the account at the end of its control path. The rules look at what kind of account that
is. They do not judge the people behind it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks.report import Finding, Rule, Unevaluated, fire
from riskdesk.schema.market_config import Account, Controller, Market, TokenControl

CHECK_VERSION = "1.2.0"

SINGLE_KEY_UPGRADE = Rule(
    id="control.single_key_upgrade",
    severity="high",
    title="One key can replace the token's code",
    template=(
        "{symbol} is a proxy, and the path that can change its code ends at {end}: "
        "{end_kind}. {path}. Whoever holds it can replace the token's code, balances "
        "included (read at block {block})."
    ),
)
SINGLE_KEY_ROLE = Rule(
    id="control.single_key_role",
    severity="high",
    title="One key holds an admin or mint role",
    template=(
        "{symbol}: the control path of {roles} ends at {end}: {end_kind}. {path}. Whoever "
        "holds it can use that power alone (read at block {block})."
    ),
)
UNSHOWN_SIGNER_UPGRADE = Rule(
    id="control.unshown_signer_upgrade",
    severity="medium",
    title="An address with no code can replace the token's code",
    template=(
        "{symbol} is a proxy, and the path that can change its code ends at {end}: "
        "{end_kind}. {path}. If one key holds it, that key can replace the token's code, "
        "balances included (read at block {block})."
    ),
)
UNSHOWN_SIGNER_ROLE = Rule(
    id="control.unshown_signer_role",
    severity="medium",
    title="An address with no code holds an admin or mint role",
    template=(
        "{symbol}: the control path of {roles} ends at {end}: {end_kind}. {path}. If one "
        "key holds it, that key can use that power alone (read at block {block})."
    ),
)
ROLE_ON_MINTER = Rule(
    id="control.single_key_on_mint_contract",
    severity="medium",
    title="One key holds a role on a contract that can mint the token",
    template=(
        "{symbol}: {end} holds {roles}. Each contract named can mint {symbol}. {end} is "
        "{end_kind}. {path}. What a role allows on such a contract is not read: if it "
        "reaches the mint, {end} can create supply alone (read at block {block})."
    ),
)
SINGLE_KEY_FREEZE = Rule(
    id="control.single_key_freeze",
    severity="medium",
    title="One key can freeze the token",
    template=(
        "{symbol}: the control path of {roles} ends at {end}: {end_kind}. {path}. Whoever "
        "holds it can pause transfers or block an address alone, which can stop a "
        "liquidation (read at block {block})."
    ),
)
NO_DELAY = Rule(
    id="control.upgrade_without_delay",
    severity="low",
    title="Upgrades take effect without a delay",
    template=(
        "{symbol} is a proxy and no timelock with a delay stands in the path that can "
        "change its code. {path}. A new implementation can go live in one transaction, "
        "with no notice to lenders (read at block {block})."
    ),
)
SAFE_MODULE = Rule(
    id="control.safe_module",
    severity="medium",
    title="A controlling Safe has modules enabled",
    template=(
        "{symbol}: the Safe {safe} ({threshold} of {signers}), which holds {roles}, has "
        "{count} module(s) enabled: {modules}. A module can make the Safe act without its "
        "signers (read at block {block})."
    ),
)
UNKNOWN = Rule(
    id="control.unknown_controller",
    severity="info",
    title="A controller the reader does not recognise",
    template=(
        "{symbol}: the control path of {roles} ends at {end}, a contract that is not a Safe "
        "or a timelock and names no owner the reader could follow. {path}. Who can act "
        "through it is not known (read at block {block})."
    ),
)

RULES: tuple[Rule, ...] = (
    SINGLE_KEY_UPGRADE,
    SINGLE_KEY_ROLE,
    UNSHOWN_SIGNER_UPGRADE,
    UNSHOWN_SIGNER_ROLE,
    ROLE_ON_MINTER,
    SINGLE_KEY_FREEZE,
    NO_DELAY,
    SAFE_MODULE,
    UNKNOWN,
)

EOA_NOTE = (
    "an address with no code: one private key, or a custody or MPC wallet whose signing "
    "policy the chain does not show"
)
DELEGATED_NOTE = "a single-key account that delegates its code (EIP-7702)"
POWER_RULES = {"admin": SINGLE_KEY_ROLE, "mint": SINGLE_KEY_ROLE, "freeze": SINGLE_KEY_FREEZE}
#: The rule for the same power when the path ends at an address with no code. The chain
#: shows one address there, not how many people must sign for it: a single private key and
#: a custody or MPC wallet look the same. What is not shown is not rated high.
UNSHOWN_RULES = {
    SINGLE_KEY_UPGRADE.id: UNSHOWN_SIGNER_UPGRADE,
    SINGLE_KEY_ROLE.id: UNSHOWN_SIGNER_ROLE,
}


def _rule(rule: Rule, end: Account) -> Rule:
    """``rule``, or its medium twin when ``end`` is an address with no code."""
    return UNSHOWN_RULES.get(rule.id, rule) if end.kind == "eoa" else rule


@dataclass(frozen=True)
class Limits:
    """The stated thresholds. Changing one changes which findings fire, so tests pin them."""

    #: A Safe that this many signers can move counts as a single key.
    single_key_threshold: int = 1
    #: A timelock counts as a delay from this many seconds.
    min_delay_seconds: int = 1


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ControllerSummary(_Model):
    """One power over the token and where its control path ends. ``None``: not applicable."""

    role: str
    power: str
    #: The contract the role is held on; ``None``: the token itself.
    on: str | None
    holder: str
    path: list[str]
    ends_at: str
    ends_at_kind: str
    threshold: int | None
    signers: int | None
    delay_seconds: int | None


class ControlReport(_Model):
    check: Literal["collateral_control"] = "collateral_control"
    check_version: Literal["1.2.0"] = "1.2.0"
    chain_id: int
    block: int
    market_id: str
    token: str
    symbol: str | None
    control: Literal["read", "not_supplied"]
    control_block: int | None
    proxy: Literal["eip1967", "zeppelinos", "not_detected"] | None
    controllers: list[ControllerSummary]
    findings: list[Finding]
    unevaluated: list[Unevaluated]


def _chain(account: Account) -> list[Account]:
    """The control path: the holder, then each account that controls the one before."""
    path = [account]
    while path[-1].controlled_by is not None:
        path.append(path[-1].controlled_by)
    return path


def _describe(account: Account) -> str:
    if account.kind == "safe":
        signers = len(account.owners or [])
        return f"Safe {account.address} ({account.threshold} of {signers})"
    if account.kind == "timelock":
        return f"timelock {account.address} ({account.delay_seconds} s)"
    names = {
        "eoa": "account with no code",
        "eoa_delegated": "delegated account",
        "zero": "zero address",
        "contract": "contract",
    }
    return f"{names[account.kind]} {account.address}"


def _single_key(account: Account, limits: Limits) -> str | None:
    """Why ``account`` is one key, or ``None`` when it is not."""
    if account.kind == "eoa":
        return EOA_NOTE
    if account.kind == "eoa_delegated":
        return DELEGATED_NOTE
    if account.kind == "safe" and (account.threshold or 0) <= limits.single_key_threshold:
        signers = len(account.owners or [])
        return f"a Safe that {account.threshold} of its {signers} signers can move"
    return None


def _delay(path: list[Account]) -> int | None:
    delays = [a.delay_seconds for a in path if a.kind == "timelock" and a.delay_seconds is not None]
    return max(delays) if delays else None


def _pointer(index: int, depth: int) -> str:
    return f"/control/controllers/{index}/account" + "/controlled_by" * depth


def _summary(controller: Controller) -> ControllerSummary:
    path = _chain(controller.account)
    end = path[-1]
    return ControllerSummary(
        role=controller.role,
        power=controller.power,
        on=controller.on,
        holder=controller.account.address,
        path=[_describe(a) for a in path],
        ends_at=end.address,
        ends_at_kind=end.kind,
        threshold=end.threshold,
        signers=len(end.owners) if end.owners is not None else None,
        delay_seconds=_delay(path),
    )


def _path_text(path: list[Account]) -> str:
    return "Path: " + ", controlled by ".join(_describe(a) for a in path)


def check_control(
    market: Market, control: TokenControl | None, limits: Limits | None = None
) -> ControlReport:
    """Apply every rule in ``RULES`` to the market's collateral token.

    ``control`` is the token's control document. Without one, or with one for another
    token or chain, every rule is reported as unevaluated, never as passed.
    """
    limits = limits or Limits()
    token = market.collateral_token.address
    symbol = market.collateral_token.symbol.value
    if control is not None and (control.chain_id, control.token) != (market.chain_id, token):
        control = None

    def report(
        findings: list[Finding], unevaluated: list[Unevaluated], rows: list[ControllerSummary]
    ) -> ControlReport:
        return ControlReport(
            chain_id=market.chain_id,
            block=market.block,
            market_id=market.market_id,
            token=token,
            symbol=symbol,
            control="read" if control else "not_supplied",
            control_block=control.block if control else None,
            proxy=control.proxy.kind if control else None,
            controllers=rows,
            findings=findings,
            unevaluated=unevaluated,
        )

    if control is None:
        reason = "no control document was supplied for the collateral token"
        skipped = [
            Unevaluated(rule=r.id, reason=reason, evidence=["/collateral_token/address"])
            for r in RULES
        ]
        return report([], skipped, [])

    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []
    common = {"symbol": symbol or token, "block": control.block}
    indexed = list(enumerate(control.controllers))

    # Upgrade: the proxy admin's path.
    upgrade = [(i, c) for i, c in indexed if c.power == "upgrade"]
    if control.proxy.kind != "not_detected" and not upgrade:
        reason = (
            "the token is a proxy with no admin in its admin slot: the right to upgrade sits "
            "in the implementation (as in UUPS) or in a beacon, and is not read"
        )
        unevaluated += [
            Unevaluated(rule=r.id, reason=reason, evidence=["/control/proxy/admin"])
            for r in (SINGLE_KEY_UPGRADE, UNSHOWN_SIGNER_UPGRADE, NO_DELAY)
        ]
    for i, controller in upgrade:
        path = _chain(controller.account)
        end = path[-1]
        cites = [_pointer(i, d) for d in range(len(path))] + ["/control/proxy"]
        why = _single_key(end, limits)
        if why:
            findings.append(
                fire(
                    _rule(SINGLE_KEY_UPGRADE, end),
                    end.address,
                    cites,
                    **common,
                    end=end.address,
                    end_kind=why,
                    path=_path_text(path),
                )
            )
        if (_delay(path) or 0) < limits.min_delay_seconds:
            findings.append(fire(NO_DELAY, token, cites, **common, path=_path_text(path)))

    # Roles: one finding per rule and end account, naming every role that ends there.
    roles = [(i, c) for i, c in indexed if c.power in POWER_RULES and c.on is None]
    if not roles:
        reason = (
            "none of the role getters the reader knows answered: the token has no such "
            "role, or keeps its roles behind another interface"
        )
        unevaluated += [
            Unevaluated(rule=r.id, reason=reason, evidence=["/control/not_found"])
            for r in (SINGLE_KEY_ROLE, UNSHOWN_SIGNER_ROLE, SINGLE_KEY_FREEZE)
        ]
    unevaluated += [
        Unevaluated(rule=rule.id, reason=cut, evidence=["/control/incomplete"])
        for cut in control.incomplete
        for rule in (SINGLE_KEY_ROLE, UNSHOWN_SIGNER_ROLE)
    ]
    grouped: dict[tuple[str, str], list[tuple[int, Controller]]] = {}
    for i, controller in roles:
        end = _chain(controller.account)[-1]
        if _single_key(end, limits):
            grouped.setdefault(
                (_rule(POWER_RULES[controller.power], end).id, end.address), []
            ).append((i, controller))
    by_id = {r.id: r for r in RULES}
    for (rule_id, _address), members in grouped.items():
        i, first = members[0]
        path = _chain(first.account)
        end = path[-1]
        findings.append(
            fire(
                by_id[rule_id],
                end.address,
                [_pointer(n, len(_chain(c.account)) - 1) for n, c in members],
                **common,
                roles=", ".join(c.role for _, c in members),
                end=end.address,
                end_kind=_single_key(end, limits),
                path=_path_text(path),
            )
        )

    # Roles on a contract that can mint the token: one finding per end account.
    if control.role_events is None:
        unevaluated.append(
            Unevaluated(
                rule=ROLE_ON_MINTER.id,
                reason=(
                    "the token's role events were not read, so the contracts that hold a "
                    "role on it, and who holds a role on those, are not known"
                ),
                evidence=["/control/role_events"],
            )
        )
    minters = {c.account.address for c in control.controllers if c.power == "mint" and not c.on}
    behind: dict[str, list[tuple[int, Controller]]] = {}
    for i, controller in indexed:
        if controller.on in minters and _single_key(_chain(controller.account)[-1], limits):
            behind.setdefault(_chain(controller.account)[-1].address, []).append((i, controller))
    for members in behind.values():
        path = _chain(members[0][1].account)
        end = path[-1]
        findings.append(
            fire(
                ROLE_ON_MINTER,
                end.address,
                [_pointer(n, len(_chain(c.account)) - 1) for n, c in members],
                **common,
                roles=", ".join(f"{c.role} on {c.on}" for _, c in members),
                end=end.address,
                end_kind=_single_key(end, limits),
                path=_path_text(path),
            )
        )

    # Safes with modules, anywhere in a control path.
    safes: dict[str, tuple[Account, list[str], list[str]]] = {}
    unknown: dict[str, tuple[list[Account], list[str], list[str]]] = {}
    for i, controller in indexed:
        path = _chain(controller.account)
        for depth, account in enumerate(path):
            if account.kind == "safe" and account.modules:
                entry = safes.setdefault(account.address, (account, [], []))
                entry[1].append(controller.role)
                entry[2].append(_pointer(i, depth) + "/modules")
            elif account.kind == "safe" and account.modules is None:
                unevaluated.append(
                    Unevaluated(
                        rule=SAFE_MODULE.id,
                        reason=f"the Safe {account.address} did not list its modules",
                        evidence=[_pointer(i, depth)],
                    )
                )
        end = path[-1]
        if end.kind == "contract":
            entry2 = unknown.setdefault(end.address, (path, [], []))
            entry2[1].append(controller.role)
            entry2[2].append(_pointer(i, len(path) - 1))
    for safe, held, cites in safes.values():
        findings.append(
            fire(
                SAFE_MODULE,
                safe.address,
                cites,
                **common,
                safe=safe.address,
                threshold=safe.threshold,
                signers=len(safe.owners or []),
                roles=", ".join(held),
                count=f"{len(safe.modules or [])}{'' if safe.modules_complete else ' or more'}",
                modules=", ".join(safe.modules or []),
            )
        )
    for path, held, cites in unknown.values():
        findings.append(
            fire(
                UNKNOWN,
                path[-1].address,
                cites,
                **common,
                roles=", ".join(held),
                end=path[-1].address,
                path=_path_text(path),
            )
        )

    order = {r.id: n for n, r in enumerate(RULES)}
    findings.sort(key=lambda f: order[f.rule])
    seen: set[tuple[str, str]] = set()
    unique = []
    for item in unevaluated:
        if (item.rule, item.reason) not in seen:
            seen.add((item.rule, item.reason))
            unique.append(item)
    return report(findings, unique, [_summary(c) for c in control.controllers])
