"""Exit check: can lenders leave this market, and is a liquidator paid to clear it?

``check_exit`` takes a market configuration document and, optionally, the documents of
vaults on the same chain. Pure and offline: it reads nothing but the documents it is
given.

It measures three things from state the market document already holds: how much of the
supply can be withdrawn at the block, how much of the supply one vault holds, and the
incentive Morpho pays a liquidator at this market's LLTV. With a sale quote document, it
also says whether selling seized collateral on the venue quoted repays the debt.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks.oracle import check_oracle
from riskdesk.checks.report import Finding, Rule, Unevaluated, fire
from riskdesk.schema.market_config import (
    Market,
    MarketQuote,
    Observed,
    Token,
    Vault,
    VaultV2,
)

CHECK_VERSION = "1.2.0"

NO_LIQUIDITY = Rule(
    id="exit.no_liquidity",
    severity="high",
    title="Lenders cannot withdraw",
    template=(
        "Utilization is {utilization}: {available} of {supply} supplied can be withdrawn "
        "at block {block}. The limit is {limit}. A lender, or a vault that lends here, "
        "leaves only as borrowers repay or new lenders arrive."
    ),
)
HIGH_UTILIZATION = Rule(
    id="exit.high_utilization",
    severity="medium",
    title="Little liquidity left to withdraw",
    template=(
        "Utilization is {utilization}: {available} of {supply} supplied can be withdrawn "
        "at block {block}. The limit is {limit}. A large withdrawal or a new borrow "
        "takes the market to 100%."
    ),
)
VAULT_CONCENTRATION = Rule(
    id="exit.vault_concentration",
    severity="medium",
    title="One vault supplies most of the market",
    template=(
        "{vault} ({name}) supplies {position}, {share} of this market's supply (vault read "
        "at block {vault_block}). The limit is {limit}. {available} can be withdrawn now, "
        "{withdrawable} of that position: the vault cannot leave at once, and the market "
        "depends on it staying."
    ),
)
THIN_INCENTIVE = Rule(
    id="exit.thin_liquidation_incentive",
    severity="low",
    title="Small liquidation incentive",
    template=(
        "At an LLTV of {lltv} Morpho pays a liquidator {incentive} on the debt repaid. The "
        "limit is {limit}. Selling the seized {collateral} for {loan} must cost less than "
        "that, price impact and gas included, or liquidation does not pay."
    ),
)

SALE_BELOW_DEBT = Rule(
    id="exit.sale_below_debt",
    severity="low",
    title="Selling the collateral on the quoted venue does not repay the debt",
    template=(
        "At block {block}, selling {sold} through {venue} returns {returned}. The oracle "
        "values that collateral at {value}, and a liquidator who seizes it repays {repaid} "
        "(incentive {incentive}). The sale is {shortfall} below the oracle value: on this "
        "venue even a liquidation of {size} of the borrow loses money. Other venues and "
        "redemption are not read."
    ),
)
SALE_BELOW_BORROW_LIMIT = Rule(
    id="exit.sale_below_borrow_limit",
    severity="high",
    title="The collateral sells for less than the market lends against it",
    template=(
        "At block {block}, selling {sold} ({size} of the borrow) through {venue} returns "
        "{returned}, {shortfall} below the {value} the oracle gives it. The oracle does "
        "not follow a market price ({source}), and the market lends up to {lltv} of that "
        "value: a borrower at the limit owes more than the collateral sells for. Other "
        "venues and redemption are not read."
    ),
)
THIN_SALE_LIQUIDITY = Rule(
    id="exit.thin_sale_liquidity",
    severity="info",
    title="The quoted venue absorbs only small liquidations",
    template=(
        "At block {block}, selling collateral worth {size} of the borrow ({sold}) through "
        "{venue} returns {returned}, {shortfall} below its oracle value of {value}; the "
        "liquidator repays {repaid} (incentive {incentive}). A sale worth {paying} of the "
        "borrow still repays its debt. The limit is {limit} of the borrow. Other venues "
        "and redemption are not read."
    ),
)

RULES: tuple[Rule, ...] = (
    NO_LIQUIDITY,
    HIGH_UTILIZATION,
    VAULT_CONCENTRATION,
    THIN_INCENTIVE,
    SALE_BELOW_DEBT,
    SALE_BELOW_BORROW_LIMIT,
    THIN_SALE_LIQUIDITY,
)
VENUES = {"uniswap_v3": "Uniswap v3"}

WAD = 10**18
#: Morpho Blue ``ConstantsLib``: the incentive grows as the LLTV falls, up to 15%.
LIQUIDATION_CURSOR = 3 * 10**17
MAX_LIQUIDATION_INCENTIVE_FACTOR = 115 * 10**16


@dataclass(frozen=True)
class Limits:
    """The stated thresholds. Changing one changes which findings fire, so tests pin them."""

    #: Utilization from which withdrawals are in effect blocked, in basis points.
    blocked_bps: int = 9_990
    #: Utilization above the interest rate model's 90% target, in basis points.
    high_utilization_bps: int = 9_500
    #: One vault's share of the market's supply, in basis points.
    vault_share_bps: int = 5_000
    #: The liquidation incentive, in basis points of the debt repaid.
    min_incentive_bps: int = 150
    #: The largest sale that must repay its debt on the quoted venue: the oracle value of
    #: the collateral sold, in basis points of the market's borrow.
    sale_size_bps: int = 100
    #: A sale that returns less than this share of the oracle value, in basis points, is an
    #: empty route, not a price.
    empty_route_bps: int = 100


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VaultPosition(_Model):
    """What one supplied vault lends in this market."""

    vault: str
    name: str | None
    kind: str
    block: int
    supply_assets: str
    share_bps: int | None


class Sale(_Model):
    """One quoted sale of collateral, and whether it repays the debt it clears."""

    size_bps: int
    amount_in: str
    oracle_value: str
    #: The debt a liquidator repays to seize that collateral: the oracle value over the
    #: incentive factor.
    debt_repaid: str | None
    amount_out: str | None
    #: How far the sale is below the oracle value, in basis points; negative when above.
    shortfall_bps: int | None
    repays: bool | None
    pools: list[str]


class ExitReport(_Model):
    """What was measured. ``None`` means not measured, never zero."""

    check: Literal["exit"] = "exit"
    check_version: Literal["1.2.0"] = "1.2.0"
    chain_id: int
    block: int
    market_id: str
    total_supply_assets: str | None
    total_borrow_assets: str | None
    available_liquidity: str | None
    utilization_bps: int | None
    liquidation_incentive_bps: int | None
    vaults_supplied: int
    positions: list[VaultPosition]
    quote_block: int | None
    sales: list[Sale]
    findings: list[Finding]
    unevaluated: list[Unevaluated]


def liquidation_incentive_factor(lltv: int) -> int:
    """Morpho Blue's incentive factor in WAD, as ``Morpho.liquidate`` computes it."""
    return min(
        MAX_LIQUIDATION_INCENTIVE_FACTOR,
        WAD * WAD // (WAD - LIQUIDATION_CURSOR * (WAD - lltv) // WAD),
    )


def _int(observed: Observed) -> int | None:
    return (
        int(str(observed.value)) if observed.status == "ok" and observed.value is not None else None
    )


def _amount(raw: int, token: Token) -> str:
    symbol = token.symbol.value or token.address
    decimals = token.decimals.value
    if decimals is None:
        return f"{raw} base units of {symbol}"
    if raw >= 1_000 * 10**decimals:
        return f"{raw // 10**decimals:,} {symbol}"
    if 0 < raw * 10_000 < 10**decimals:
        return f"{raw} base units of {symbol}"
    # A small amount keeps four decimals: a sale of 0.4 BTC is not a sale of 0.
    return f"{raw * 10_000 // 10**decimals / 10_000:,.4f}".rstrip("0").rstrip(".") + f" {symbol}"


def _percent(bps: int) -> str:
    return f"{bps / 100:.2f}%"


def _position(vault: Vault | VaultV2, market_id: str) -> int | None:
    """What ``vault`` supplies in the market, or ``None`` when it does not lend there."""
    if isinstance(vault, Vault):
        for allocation in vault.allocations:
            if allocation.market_id == market_id:
                return _int(allocation.supply_assets)
        return None
    total, found = 0, False
    for adapter in vault.adapters.value or []:
        for entry in adapter.markets.value or []:
            supplied = _int(entry.expected_supply_assets)
            if entry.market_id == market_id and supplied is not None:
                total, found = total + supplied, True
    return total if found else None


def _sales(
    market: Market,
    quote: MarketQuote | None,
    factor: int | None,
    limits: Limits,
    findings: list[Finding],
    unevaluated: list[Unevaluated],
) -> list[Sale]:
    """Judge each quoted sale against the debt it repays, and the smallest one against
    what the market lends."""

    def skip(reason: str, evidence: list[str]) -> None:
        unevaluated.extend(
            Unevaluated(rule=rule.id, reason=reason, evidence=evidence)
            for rule in (SALE_BELOW_DEBT, SALE_BELOW_BORROW_LIMIT, THIN_SALE_LIQUIDITY)
        )

    if quote is None:
        if factor is not None:
            skip("no sale quote document was supplied", ["/market_id"])
        return []  # with no incentive either, there is no liquidation to judge
    if (quote.chain_id, quote.market_id) != (market.chain_id, market.market_id):
        raise ValueError(f"the sale quote is for market {quote.market_id}, not {market.market_id}")
    sales = []
    for asked in quote.quotes:
        value, out = int(asked.oracle_value), asked.amount_out
        repaid = value * WAD // factor if factor else None
        sales.append(
            Sale(
                size_bps=asked.size_bps,
                amount_in=asked.amount_in,
                oracle_value=asked.oracle_value,
                debt_repaid=str(repaid) if repaid is not None else None,
                amount_out=out,
                shortfall_bps=(value - int(out)) * 10_000 // value if out and value else None,
                repays=int(out) >= repaid if out and repaid is not None else None,
                pools=[swap.pool for swap in asked.route],
            )
        )
    if factor is None:
        pass  # an idle market, or an LLTV already reported as unknown
    elif not sales:
        skip(
            "nothing is borrowed, or the oracle gave no price, at the quote's block",
            ["/quote/total_borrow_assets", "/quote/oracle_price"],
        )
    elif all(sale.amount_out is None for sale in sales):
        venue = VENUES[quote.venue]
        skip(
            f"no {venue} route sells the collateral for the loan token; "
            "other venues and redemption are not read",
            ["/quote/pools"],
        )
    else:
        collateral, loan = market.collateral_token, market.loan_token
        judged = [sale for sale in sales if sale.size_bps <= limits.sale_size_bps]
        failing = next((sale for sale in judged if not sale.repays), None)
        paying = [sale for sale in judged if sale.repays]
        if failing is not None:
            number = sales.index(failing)
            values = {
                "block": quote.block,
                "venue": VENUES[quote.venue],
                "sold": _amount(int(failing.amount_in), collateral),
                "returned": _amount(int(failing.amount_out or 0), loan),
                "value": _amount(int(failing.oracle_value), loan),
                "repaid": _amount(int(failing.debt_repaid or 0), loan),
                "incentive": _percent((factor - WAD) * 10_000 // WAD),
                "shortfall": (
                    _percent(failing.shortfall_bps)
                    if failing.shortfall_bps is not None
                    else "100.00%"
                ),
                "size": _percent(failing.size_bps),
            }
            cites = [f"/quote/quotes/{number}", "/quote/oracle_price", "/lltv"]
            if not paying or paying[0].size_bps > failing.size_bps:
                findings.append(fire(SALE_BELOW_DEBT, market.market_id, cites, **values))
            else:
                findings.append(
                    fire(
                        THIN_SALE_LIQUIDITY,
                        market.market_id,
                        cites,
                        **values,
                        paying=_percent(paying[0].size_bps),
                        limit=_percent(limits.sale_size_bps),
                    )
                )
    _borrow_limit(market, quote, sales, limits, findings, unevaluated)
    return sales


def _borrow_limit(
    market: Market,
    quote: MarketQuote,
    sales: list[Sale],
    limits: Limits,
    findings: list[Finding],
    unevaluated: list[Unevaluated],
) -> None:
    """Fire when an oracle that follows no market price values the collateral above what
    the smallest quoted sale returns, by more than the market's margin (1 - LLTV)."""
    report = check_oracle(market)
    rates = [leg for leg in report.legs if leg.category == "exchange_rate"]
    if report.classification == "fixed_price":
        source = "a fixed price"
    elif rates:
        source = "an exchange rate: " + ", ".join(leg.role for leg in rates)
    else:
        return  # the oracle follows a market price, or its source is unknown
    lltv = _int(market.lltv)
    quoted = [sale for sale in sales if sale.amount_out is not None and int(sale.oracle_value)]
    if lltv is None or not quoted:
        return  # already reported: an unknown LLTV, or no route (see ``_sales``)
    sale = min(quoted, key=lambda item: item.size_bps)
    value, out = int(sale.oracle_value), int(sale.amount_out or 0)
    number = sales.index(sale)
    if out * 10_000 < value * limits.empty_route_bps:
        reason = (
            f"the smallest quoted sale returns under {_percent(limits.empty_route_bps)} of "
            "the oracle value: the route is empty, which says nothing about the price"
        )
        unevaluated.append(
            Unevaluated(
                rule=SALE_BELOW_BORROW_LIMIT.id,
                reason=reason,
                evidence=[f"/quote/quotes/{number}"],
            )
        )
        return
    if out * WAD < value * lltv:
        findings.append(
            fire(
                SALE_BELOW_BORROW_LIMIT,
                market.market_id,
                [f"/quote/quotes/{number}", "/quote/oracle_price", "/lltv", "/oracle"],
                block=quote.block,
                venue=VENUES[quote.venue],
                sold=_amount(int(sale.amount_in), market.collateral_token),
                size=_percent(sale.size_bps),
                returned=_amount(out, market.loan_token),
                value=_amount(value, market.loan_token),
                shortfall=_percent((value - out) * 10_000 // value),
                source=source,
                lltv=_percent(lltv * 10_000 // WAD),
            )
        )


def check_exit(
    market: Market,
    vaults: list[Vault | VaultV2] | None = None,
    limits: Limits | None = None,
    quote: MarketQuote | None = None,
) -> ExitReport:
    """Apply every rule in ``RULES`` to the market.

    ``vaults`` are vault documents read on the same chain; others are ignored. With none,
    the concentration rule is reported as unevaluated, never as passed. ``quote`` is the
    market's sale quote document; without it the two sale rules are unevaluated.
    """
    limits = limits or Limits()
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []
    supply = _int(market.state.total_supply_assets)
    borrow = _int(market.state.total_borrow_assets)
    loan = market.loan_token
    available = utilization = None

    if supply is None or borrow is None:
        reason = "the market's supply or borrow is unknown"
        unevaluated += [
            Unevaluated(rule=r.id, reason=reason, evidence=["/state"])
            for r in (NO_LIQUIDITY, HIGH_UTILIZATION)
        ]
    elif supply > 0:
        available = max(supply - borrow, 0)
        utilization = min(borrow * 10_000 // supply, 10_000)
        cites = ["/state/total_supply_assets", "/state/total_borrow_assets"]
        values = {
            "utilization": _percent(utilization),
            "available": _amount(available, loan),
            "supply": _amount(supply, loan),
            "block": market.block,
        }
        if utilization >= limits.blocked_bps:
            findings.append(
                fire(
                    NO_LIQUIDITY,
                    market.market_id,
                    cites,
                    **values,
                    limit=_percent(limits.blocked_bps),
                )
            )
        elif utilization >= limits.high_utilization_bps:
            limit = _percent(limits.high_utilization_bps)
            findings.append(fire(HIGH_UTILIZATION, market.market_id, cites, **values, limit=limit))
    else:
        available, utilization = 0, None

    same_chain = [v for v in vaults or [] if v.chain_id == market.chain_id]
    positions: list[VaultPosition] = []
    if not same_chain:
        reason = "no vault document on this chain was supplied"
        unevaluated.append(
            Unevaluated(rule=VAULT_CONCENTRATION.id, reason=reason, evidence=["/market_id"])
        )
    for vault in same_chain:
        held = _position(vault, market.market_id)
        if not held:
            continue
        share = held * 10_000 // supply if supply else None
        positions.append(
            VaultPosition(
                vault=vault.address,
                name=vault.name.value,
                kind=vault.kind,
                block=vault.block,
                supply_assets=str(held),
                share_bps=share,
            )
        )
        if share is not None and share >= limits.vault_share_bps and available is not None:
            findings.append(
                fire(
                    VAULT_CONCENTRATION,
                    vault.address,
                    [
                        "/state/total_supply_assets",
                        "/state/total_borrow_assets",
                        f"/vault/{vault.address}",
                    ],
                    vault=vault.address,
                    name=vault.name.value or "unnamed",
                    position=_amount(held, loan),
                    share=_percent(share),
                    vault_block=vault.block,
                    limit=_percent(limits.vault_share_bps),
                    available=_amount(available, loan),
                    withdrawable=_percent(min(available * 10_000 // held, 10_000)),
                )
            )
    positions.sort(key=lambda p: -int(p.supply_assets))

    lltv = _int(market.lltv)
    incentive = None
    if lltv is None:
        unevaluated.append(
            Unevaluated(
                rule=THIN_INCENTIVE.id, reason="the market's LLTV is unknown", evidence=["/lltv"]
            )
        )
    elif 0 < lltv < WAD:
        incentive = (liquidation_incentive_factor(lltv) - WAD) * 10_000 // WAD
        if incentive < limits.min_incentive_bps:
            findings.append(
                fire(
                    THIN_INCENTIVE,
                    market.market_id,
                    ["/lltv"],
                    lltv=_percent(lltv * 10_000 // WAD),
                    incentive=_percent(incentive),
                    limit=_percent(limits.min_incentive_bps),
                    collateral=market.collateral_token.symbol.value
                    or market.collateral_token.address,
                    loan=loan.symbol.value or loan.address,
                )
            )
    # An LLTV of zero is an idle market: nothing is borrowed, so nothing is liquidated.
    factor = liquidation_incentive_factor(lltv) if lltv is not None and 0 < lltv < WAD else None
    sales = _sales(market, quote, factor, limits, findings, unevaluated)

    order = {r.id: n for n, r in enumerate(RULES)}
    findings.sort(key=lambda f: order[f.rule])
    return ExitReport(
        chain_id=market.chain_id,
        block=market.block,
        market_id=market.market_id,
        total_supply_assets=str(supply) if supply is not None else None,
        total_borrow_assets=str(borrow) if borrow is not None else None,
        available_liquidity=str(available) if available is not None else None,
        utilization_bps=utilization,
        liquidation_incentive_bps=incentive,
        vaults_supplied=len(same_chain),
        positions=positions,
        quote_block=quote.block if quote else None,
        sales=sales,
        findings=findings,
        unevaluated=unevaluated,
    )
