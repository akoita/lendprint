"""Collateral backing check: what does the token a market lends against rest on?

``check_backing`` takes a market configuration document and the ``TokenBacking`` document
of its collateral token (read once and cached) and returns a report. Pure and offline: it
reads nothing but the documents it is given.

The backing document is a chain of layers: the token, the token it converts into, and so
on. The rules look at the shape of that chain. They do not value the assets at its end.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks.report import Finding, Rule, Unevaluated, fire
from riskdesk.schema.market_config import Layer, Market, TokenBacking

CHECK_VERSION = "1.0.0"

CIRCULAR = Rule(
    id="backing.circular",
    severity="high",
    title="The backing chain loops",
    template=(
        "{symbol}: the chain of tokens it converts into comes back to {repeat}. {chain}. "
        "The token is backed, in part, by itself (read at block {block})."
    ),
)
OWN_MARKET = Rule(
    id="backing.own_market",
    severity="high",
    title="The collateral is backed by deposits in this market",
    template=(
        "{symbol}: {vault} ({vault_symbol}), a layer of its backing, is a MetaMorpho vault "
        "with this market in its withdraw queue. The collateral can hold deposits lent "
        "against itself: a loss here lowers the value of the collateral that secures it "
        "(read at block {block})."
    ),
)
DEEP = Rule(
    id="backing.deep_chain",
    severity="medium",
    title="Long dependency chain",
    template=(
        "{symbol} rests on {depth} layer(s) below it; the limit is {limit}. {chain}. Each "
        "layer adds a contract, an exchange rate and an owner that can fail (read at block "
        "{block})."
    ),
)
BRIDGE = Rule(
    id="backing.bridge_dependency",
    severity="low",
    title="Supply can be created through a bridge",
    template=(
        "{symbol}: {layer} ({layer_symbol}) names {count} bridge(s): {bridges}. Its supply "
        "on this chain depends on messages from another chain being honest (read at block "
        "{block})."
    ),
)
RATE = Rule(
    id="backing.rate_unknown",
    severity="info",
    title="A layer's exchange rate could not be read",
    template=(
        "{symbol}: {layer} ({layer_symbol}) converts into {underlying} through {via}, and "
        "none of the rate calls the reader knows answered. How much of the underlying one "
        "token stands for is not known (read at block {block})."
    ),
)

RULES: tuple[Rule, ...] = (CIRCULAR, OWN_MARKET, DEEP, BRIDGE, RATE)
BRIDGE_NAMES = {
    "layerzero": "LayerZero endpoint",
    "ccip": "CCIP admin",
    "op_standard": "OP Stack standard bridge",
    "custom": "bridge",
}


@dataclass(frozen=True)
class Limits:
    """The stated thresholds. Changing one changes which findings fire, so tests pin them."""

    #: Layers below the collateral token. PT, its SY, a vault share and its asset make 3.
    max_depth: int = 3


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LayerSummary(_Model):
    """One layer as the report shows it. ``None`` means not read or not applicable."""

    address: str
    symbol: str | None
    kind: str
    via: str | None
    rate: str | None
    rate_call: str | None
    bridges: list[str]


class BackingReport(_Model):
    check: Literal["collateral_backing"] = "collateral_backing"
    check_version: Literal["1.0.0"] = "1.0.0"
    chain_id: int
    block: int
    market_id: str
    token: str
    symbol: str | None
    backing: Literal["read", "not_supplied"]
    backing_block: int | None
    depth: int | None
    complete: bool | None
    layers: list[LayerSummary]
    findings: list[Finding]
    unevaluated: list[Unevaluated]


def _name(layer: Layer) -> str:
    return layer.symbol or layer.address


def _chain_text(layers: list[Layer]) -> str:
    parts = [_name(layers[0])]
    for upper, lower in itertools.pairwise(layers):
        parts.append(f"{upper.via} {_name(lower)}")
    return "Chain: " + " -> ".join(parts)


def check_backing(
    market: Market, backing: TokenBacking | None, limits: Limits | None = None
) -> BackingReport:
    """Apply every rule in ``RULES`` to the market's collateral token.

    ``backing`` is the token's backing document. Without one, or with one for another
    token or chain, every rule is reported as unevaluated, never as passed.
    """
    limits = limits or Limits()
    token = market.collateral_token.address
    symbol = market.collateral_token.symbol.value
    if backing is not None and (backing.chain_id, backing.token) != (market.chain_id, token):
        backing = None
    if backing is None or not backing.layers:
        reason = "no backing document was supplied for the collateral token"
        return BackingReport(
            chain_id=market.chain_id,
            block=market.block,
            market_id=market.market_id,
            token=token,
            symbol=symbol,
            backing="not_supplied",
            backing_block=None,
            depth=None,
            complete=None,
            layers=[],
            findings=[],
            unevaluated=[
                Unevaluated(rule=r.id, reason=reason, evidence=["/collateral_token/address"])
                for r in RULES
            ],
        )

    layers = backing.layers
    depth = len(layers) - 1
    common = {"symbol": symbol or token, "block": backing.block}
    chain = _chain_text(layers)
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []

    if backing.cycle:
        cites = ["/backing/cycle"] + [f"/backing/layers/{i}/underlying" for i in range(len(layers))]
        findings.append(
            fire(CIRCULAR, backing.cycle, cites, **common, repeat=backing.cycle, chain=chain)
        )

    for i, layer in enumerate(layers):
        if market.market_id in (layer.morpho_markets or []):
            findings.append(
                fire(
                    OWN_MARKET,
                    layer.address,
                    [f"/backing/layers/{i}/morpho_markets", "/market_id"],
                    **common,
                    vault=layer.address,
                    vault_symbol=_name(layer),
                )
            )

    if depth > limits.max_depth:
        shown = f"at least {depth}" if backing.truncated else str(depth)
        findings.append(
            fire(
                DEEP,
                token,
                [f"/backing/layers/{i}" for i in range(len(layers))],
                **common,
                depth=shown,
                limit=limits.max_depth,
                chain=chain,
            )
        )
    elif backing.truncated:
        reason = "the walk stopped at the reader's limit with an underlying token still unread"
        unevaluated.append(
            Unevaluated(rule=DEEP.id, reason=reason, evidence=["/backing/truncated"])
        )

    for i, layer in enumerate(layers):
        if layer.bridges:
            findings.append(
                fire(
                    BRIDGE,
                    layer.address,
                    [f"/backing/layers/{i}/bridges"],
                    **common,
                    layer=layer.address,
                    layer_symbol=_name(layer),
                    count=len(layer.bridges),
                    bridges=", ".join(f"{BRIDGE_NAMES[b.kind]} {b.address}" for b in layer.bridges),
                )
            )
        # A principal token redeems one for one at maturity: it states no rate.
        if layer.kind in ("vault_share", "wrapper", "pendle_sy") and layer.rate is None:
            findings.append(
                fire(
                    RATE,
                    layer.address,
                    [f"/backing/layers/{i}"],
                    **common,
                    layer=layer.address,
                    layer_symbol=_name(layer),
                    underlying=layer.underlying,
                    via=layer.via,
                )
            )

    order = {r.id: n for n, r in enumerate(RULES)}
    findings.sort(key=lambda f: order[f.rule])
    return BackingReport(
        chain_id=market.chain_id,
        block=market.block,
        market_id=market.market_id,
        token=token,
        symbol=symbol,
        backing="read",
        backing_block=backing.block,
        depth=depth,
        complete=not backing.truncated and backing.cycle is None,
        layers=[
            LayerSummary(
                address=layer.address,
                symbol=layer.symbol,
                kind=layer.kind,
                via=layer.via,
                rate=layer.rate,
                rate_call=layer.rate_call,
                bridges=[f"{b.kind} {b.address}" for b in layer.bridges],
            )
            for layer in layers
        ],
        findings=findings,
        unevaluated=unevaluated,
    )
