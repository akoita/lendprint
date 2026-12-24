"""Collateral supply check: how did the supply of a market's collateral token just move?

``check_supply`` takes a market configuration document and the ``TokenSupply`` document of
its collateral token (mints and burns over a recent window, read once and cached). The
token's control and backing documents are optional: with both, the check can also say
whether a mint role is bounded by anything on chain. Pure and offline: it reads nothing
but the documents it is given.

A mint into a vault share or a wrapper is a deposit: the depositor paid the underlying
token for it. The rules keep that apart from a mint of a token nothing on chain backs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks.report import Finding, Rule, Unevaluated, fire
from riskdesk.schema.market_config import (
    Market,
    TokenBacking,
    TokenControl,
    TokenSupply,
)

CHECK_VERSION = "1.0.0"

LARGE_MINT = Rule(
    id="supply.large_mint",
    severity="medium",
    title="One mint created a large share of the supply",
    template=(
        "{symbol}: one mint of {amount} to {account} at block {mint_block} is {share} of "
        "the total supply ({transaction}). The limit is {limit}. Nothing the reader found "
        "on chain shows what the new tokens are backed by (window: {window} to block "
        "{block})."
    ),
)
LARGE_DEPOSIT = Rule(
    id="supply.large_deposit",
    severity="info",
    title="One deposit created a large share of the supply",
    template=(
        "{symbol}: one mint of {amount} to {account} at block {mint_block} is {share} of "
        "the total supply ({transaction}). The limit is {limit}. The token converts into "
        "{underlying}, so a mint is a deposit; one account received a large share (window: "
        "{window} to block {block})."
    ),
)
FAST_GROWTH = Rule(
    id="supply.fast_growth",
    severity="low",
    title="Supply grew fast",
    template=(
        "{symbol}: mints less burns added {net} in {window}, {share} of the total supply "
        "at block {block} ({mints} mints, {burns} burns). The limit is {limit}."
    ),
)
FAST_SHRINK = Rule(
    id="supply.fast_shrink",
    severity="low",
    title="Supply shrank fast",
    template=(
        "{symbol}: burns less mints removed {net} in {window}, {share} of the total supply "
        "at block {block} ({mints} mints, {burns} burns). The limit is {limit}."
    ),
)
UNBOUNDED = Rule(
    id="supply.unbounded_mint_authority",
    severity="low",
    title="A mint role with no on-chain bound",
    template=(
        "{symbol}: {roles} can create supply, and the token converts into nothing the "
        "reader found on chain. What limits a mint is the issuer's own reserve and "
        "process, which the chain does not show (control read at block {control_block}, "
        "backing at block {backing_block})."
    ),
)

RULES: tuple[Rule, ...] = (LARGE_MINT, LARGE_DEPOSIT, FAST_GROWTH, FAST_SHRINK, UNBOUNDED)


@dataclass(frozen=True)
class Limits:
    """The stated thresholds. Changing one changes which findings fire, so tests pin them."""

    #: One mint, in basis points of the total supply at the block.
    large_mint_bps: int = 500
    #: Net change over the window, in basis points of the total supply at the block.
    net_change_bps: int = 1_000


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SupplyReport(_Model):
    """What was measured. ``None`` means not measured, never zero."""

    check: Literal["collateral_supply"] = "collateral_supply"
    check_version: Literal["1.0.0"] = "1.0.0"
    chain_id: int
    block: int
    market_id: str
    token: str
    symbol: str | None
    supply: Literal["read", "not_supplied"]
    supply_block: int | None
    window_seconds: int | None
    total_supply: str | None
    mints: int | None
    minted: str | None
    burns: int | None
    burned: str | None
    net_change_bps: int | None
    largest_mint_bps: int | None
    findings: list[Finding]
    unevaluated: list[Unevaluated]


def _span(seconds: int) -> str:
    hours = seconds / 3_600
    return f"{hours:.1f} hours" if hours < 48 else f"{hours / 24:.1f} days"


def _percent(bps: int) -> str:
    return f"{bps / 100:.2f}%"


def _units(amount: int, decimals: int | None) -> str:
    """``amount`` in whole tokens, with up to four decimal places."""
    if decimals is None:
        return f"{amount} base units"
    whole, rest = divmod(amount, 10**decimals)
    fraction = f"{rest:0{decimals}d}"[:4].rstrip("0") if decimals else ""
    return f"{whole:,}" + (f".{fraction}" if fraction else "")


def _mine(document: object, market: Market) -> bool:
    return (getattr(document, "chain_id", None), getattr(document, "token", None)) == (
        market.chain_id,
        market.collateral_token.address,
    )


def check_supply(
    market: Market,
    supply: TokenSupply | None,
    control: TokenControl | None = None,
    backing: TokenBacking | None = None,
    limits: Limits | None = None,
) -> SupplyReport:
    """Apply every rule in ``RULES`` to the market's collateral token.

    A document for another token or chain counts as not supplied. A rule that needs a
    missing document is reported as unevaluated, never as passed.
    """
    limits = limits or Limits()
    token = market.collateral_token.address
    symbol = market.collateral_token.symbol.value
    supply = supply if supply is not None and _mine(supply, market) else None
    control = control if control is not None and _mine(control, market) else None
    backing = backing if backing is not None and _mine(backing, market) and backing.layers else None
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []
    measured: dict[str, Any] = dict.fromkeys(
        (
            "supply_block",
            "window_seconds",
            "total_supply",
            "mints",
            "minted",
            "burns",
            "burned",
            "net_change_bps",
            "largest_mint_bps",
        )
    )
    flow_rules = (LARGE_MINT, LARGE_DEPOSIT, FAST_GROWTH, FAST_SHRINK)
    total = int(supply.total_supply.value or 0) if supply else 0

    if supply is None:
        reason = "no supply document was supplied for the collateral token"
        unevaluated += [
            Unevaluated(rule=r.id, reason=reason, evidence=["/collateral_token/address"])
            for r in flow_rules
        ]
    elif total <= 0:
        reason = "totalSupply() did not answer or is zero: shares of supply cannot be computed"
        unevaluated += [
            Unevaluated(rule=r.id, reason=reason, evidence=["/supply/total_supply"])
            for r in flow_rules
        ]
        measured.update(
            supply_block=supply.block, mints=supply.mints.count, burns=supply.burns.count
        )
    else:
        window = supply.block_timestamp - supply.from_timestamp
        minted, burned = int(supply.mints.total), int(supply.burns.total)
        net = minted - burned
        net_bps = abs(net) * 10_000 // total
        decimals = supply.decimals.value
        common = {"symbol": symbol or token, "block": supply.block, "window": _span(window)}
        largest = supply.mints.largest[0] if supply.mints.largest else None
        largest_bps = int(largest.amount) * 10_000 // total if largest else 0
        measured.update(
            supply_block=supply.block,
            window_seconds=window,
            total_supply=str(total),
            mints=supply.mints.count,
            minted=str(minted),
            burns=supply.burns.count,
            burned=str(burned),
            net_change_bps=(net_bps if net >= 0 else -net_bps),
            largest_mint_bps=largest_bps,
        )
        if largest and largest_bps >= limits.large_mint_bps:
            deposit = backing is not None and backing.layers[0].underlying is not None
            if backing is None:
                # Without the backing document a deposit cannot be told from a bare mint.
                reason = "no backing document: a deposit cannot be told from a mint with no backing"
                unevaluated += [
                    Unevaluated(rule=r.id, reason=reason, evidence=["/supply/mints/largest/0"])
                    for r in (LARGE_MINT, LARGE_DEPOSIT)
                ]
            else:
                values = {
                    "amount": _units(int(largest.amount), decimals),
                    "account": largest.account,
                    "mint_block": largest.block,
                    "transaction": largest.transaction,
                    "share": _percent(largest_bps),
                    "limit": _percent(limits.large_mint_bps),
                }
                if deposit:
                    lower = backing.layers[1] if len(backing.layers) > 1 else None
                    values["underlying"] = (
                        lower.symbol if lower and lower.symbol else backing.layers[0].underlying
                    )
                findings.append(
                    fire(
                        LARGE_DEPOSIT if deposit else LARGE_MINT,
                        token,
                        ["/supply/mints/largest/0", "/supply/total_supply", "/backing/layers/0"],
                        **common,
                        **values,
                    )
                )
        if net_bps >= limits.net_change_bps:
            findings.append(
                fire(
                    FAST_GROWTH if net > 0 else FAST_SHRINK,
                    token,
                    ["/supply/mints", "/supply/burns", "/supply/total_supply"],
                    **common,
                    net=_units(abs(net), decimals),
                    share=_percent(net_bps),
                    mints=supply.mints.count,
                    burns=supply.burns.count,
                    limit=_percent(limits.net_change_bps),
                )
            )

    # A mint role on a token that converts into nothing on chain.
    if control is None or backing is None:
        missing = " and ".join(
            name for name, doc in (("control", control), ("backing", backing)) if doc is None
        )
        unevaluated.append(
            Unevaluated(
                rule=UNBOUNDED.id,
                reason=f"no {missing} document was supplied for the collateral token",
                evidence=["/collateral_token/address"],
            )
        )
    else:
        minters = [
            (i, c)
            for i, c in enumerate(control.controllers)
            if c.power == "mint" and c.account.kind != "zero"
        ]
        if minters and backing.layers[0].underlying is None:
            findings.append(
                fire(
                    UNBOUNDED,
                    token,
                    [f"/control/controllers/{i}" for i, _ in minters] + ["/backing/layers/0"],
                    symbol=symbol or token,
                    roles=", ".join(f"{c.role} ({c.account.address})" for _, c in minters),
                    control_block=control.block,
                    backing_block=backing.block,
                )
            )

    order = {r.id: n for n, r in enumerate(RULES)}
    findings.sort(key=lambda f: order[f.rule])
    return SupplyReport(
        chain_id=market.chain_id,
        block=market.block,
        market_id=market.market_id,
        token=token,
        symbol=symbol,
        supply="read" if supply else "not_supplied",
        findings=findings,
        unevaluated=unevaluated,
        **measured,
    )
