"""Where does a market's price come from, and can that source be wrong while it keeps lending?

``check_oracle`` takes a market configuration document and returns a report: the
oracle's classification, one entry per price leg, the findings, and the rules it could not
decide. It reads nothing but the document. The rule catalogue is ``RULES``; the reasoning
behind each rule is in docs/features/risk-monitoring/oracle-rules.md.

Classification reads feed descriptions. That is a heuristic, so every leg carries the reason
it was put in its category, and a leg the heuristic does not recognise is ``unknown``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from riskdesk.checks.report import Finding, Rule, Unevaluated, fire
from riskdesk.schema.market_config import Feed, Market, Observed, Token, VaultLeg

CHECK_VERSION = "1.3.0"

Category = Literal["market_price", "exchange_rate", "pool_price", "unknown"]
Classification = Literal[
    "market_price", "exchange_rate", "pool_price", "fixed_price", "composite", "unknown"
]

FIXED = Rule(
    id="oracle.fixed_price",
    severity="high",
    title="Fixed price",
    template=(
        "The oracle returns a constant: no feed and no vault, so price() is always "
        "SCALE_FACTOR ({scale_factor}). If {collateral} trades away from {loan}, the market "
        "keeps lending at the old price."
    ),
)
EXCHANGE_RATE = Rule(
    id="oracle.exchange_rate",
    severity="medium",
    title="Exchange rate instead of a market price",
    template=(
        "{leg} reports what the issuer says {asset} is worth ({source}), not what it trades "
        "for. If {asset} trades below that value, the market does not see it."
    ),
)
IMPLICIT_PEG = Rule(
    id="oracle.implicit_peg",
    severity="medium",
    title="Composite with a fixed leg",
    template=(
        "The price chain treats one {from_asset} as worth exactly one {to_asset}: no feed "
        "converts between them. If the two trade apart, the market does not see it."
    ),
)
POOL_LIQUIDITY = Rule(
    id="oracle.pool_liquidity",
    severity="high",
    title="Pool price with thin liquidity",
    template=(
        "{leg} prices from a Pendle pool whose PT reserve is worth {liquidity}, less than "
        "{multiple} times the market's borrow of {borrow}. Moving that pool moves the "
        "market's price."
    ),
)
HEARTBEAT = Rule(
    id="oracle.heartbeat",
    severity="medium",
    title="Updates further apart than the limit",
    template=(
        "{leg} ({description}) {basis} {heartbeat} seconds without an update, longer than "
        "the {limit}-second limit. The market can lend on a price that old."
    ),
)
SCALE_MISMATCH = Rule(
    id="oracle.scale_mismatch",
    severity="critical",
    title="Decimals mismatch",
    template=(
        "SCALE_FACTOR is {actual}, but the token and feed decimals call for {expected}. "
        "The price is off by a factor of {factor}."
    ),
)
INVERTED_FEED = Rule(
    id="oracle.inverted_feed",
    severity="critical",
    title="Feed used upside down",
    template=(
        "{leg} quotes {feed_pair}, but the price chain reaches it holding {holding}. The "
        "oracle multiplies by it, so the conversion runs the wrong way."
    ),
)
UNKNOWN_SOURCE = Rule(
    id="oracle.unknown_source",
    severity="info",
    title="Price source not recognised",
    template="The risk desk cannot tell where this price comes from: {reason}. Review it by hand.",
)

RULES: tuple[Rule, ...] = (
    FIXED,
    EXCHANGE_RATE,
    IMPLICIT_PEG,
    POOL_LIQUIDITY,
    HEARTBEAT,
    SCALE_MISMATCH,
    INVERTED_FEED,
    UNKNOWN_SOURCE,
)

# Tokens that a contract redeems one for one, so treating them as equal is not an assumption.
ONE_FOR_ONE = {"WETH": "ETH"}

_PAIR = re.compile(r"([A-Za-z][A-Za-z0-9.\-]*)\s*/\s*([A-Za-z][A-Za-z0-9.\-]*)")
_EXCHANGE_RATE = re.compile(
    r"exchange rate|\bNAV\b|redemption|fundamental|conversion rate", re.IGNORECASE
)
_POOL = re.compile(r"\bpendle\b", re.IGNORECASE)
_PYTH = re.compile(r"\bpyth\b", re.IGNORECASE)


@dataclass(frozen=True)
class Limits:
    """The stated thresholds. Changing one changes which findings fire, so tests pin them."""

    max_heartbeat_seconds: int = 86_400
    #: Added to the heartbeat limit for *measured* gaps: a feed on a 24-hour heartbeat lands
    #: its update some seconds late, so its measured gaps sit just above 86,400.
    update_gap_grace_seconds: int = 3_600
    min_pool_liquidity_multiple: int = 2


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Leg(_Model):
    """One step of the price: a feed or an ERC-4626 conversion."""

    source: str
    role: str
    category: Category
    pair: list[str] | None
    reason: str


class OracleReport(_Model):
    check: Literal["oracle_source"] = "oracle_source"
    check_version: Literal["1.3.0"] = "1.3.0"
    chain_id: int
    block: int
    market_id: str
    oracle: str
    classification: Classification
    legs: list[Leg]
    findings: list[Finding]
    unevaluated: list[Unevaluated]


def _value(observed: Observed) -> object | None:
    return observed.value if observed.status == "ok" else None


def _pair(description: str | None) -> list[str] | None:
    match = _PAIR.search(description or "")
    return [match.group(1), match.group(2)] if match else None


def classify_feed(feed: Feed, source: str) -> Leg:
    description = _value(feed.description)
    text = str(description or "")
    pair = _pair(text)
    category: Category
    if description is None:
        category, reason = "unknown", "description() did not answer"
    elif _EXCHANGE_RATE.search(text):
        category, reason = "exchange_rate", f"description names an exchange rate or NAV: {text!r}"
    elif _POOL.search(text):
        category = "pool_price"
        reason = f"description names a Pendle PT oracle, which prices from the Pendle pool's TWAP: {text!r}"
        if feed.pool.status == "ok" and feed.pool.value is not None and feed.pool.value.expired:
            reason += ". The PT has matured, so the oracle no longer reads the pool"
    elif _PYTH.search(text):
        category, reason = (
            "market_price",
            f"description names Pyth, an aggregated market price: {text!r}",
        )
    elif feed.kind == "chainlink_proxy" and pair:
        category, reason = "market_price", f"Chainlink proxy for a trading pair: {text!r}"
    else:
        category = "unknown"
        reason = f"not a Chainlink proxy, and the description does not say how the price is made: {text!r}"
    return Leg(source=source, role=feed.role, category=category, pair=pair, reason=reason)


def _legs(market: Market) -> list[Leg]:
    legs = [
        Leg(
            source=f"/oracle/vaults/{i}",
            role=vault.role,
            category="exchange_rate",
            pair=None,
            reason="ERC-4626 convertToAssets: the vault's own share price",
        )
        for i, vault in enumerate(market.oracle.vaults)
    ]
    legs += [
        classify_feed(feed, f"/oracle/feeds/{i}") for i, feed in enumerate(market.oracle.feeds)
    ]
    return legs


def _classification(market: Market, legs: list[Leg]) -> Classification:
    if market.oracle.kind == "unknown":
        return "unknown"
    if _value(market.oracle.fixed_price) is True:
        return "fixed_price"
    categories = {leg.category for leg in legs}
    if not categories or "unknown" in categories:
        return "unknown"
    if len(categories) == 1:
        return categories.pop()
    return "composite"


def _norm(symbol: str) -> str:
    upper = symbol.upper()
    return ONE_FOR_ONE.get(upper, upper)


def _power_of_ten(n: int) -> int | None:
    if n <= 0:
        return None
    text = str(n)
    return len(text) - 1 if text == "1" + "0" * (len(text) - 1) else None


def _vault(market: Market, side: str) -> tuple[int, VaultLeg] | None:
    """The ERC-4626 leg on the ``base`` or ``quote`` side, with its index, if there is one."""
    for i, vault in enumerate(market.oracle.vaults):
        if vault.role == f"{side}_vault":
            return i, vault
    return None


def _scale(market: Market) -> tuple[list[Finding], list[Unevaluated]]:
    """SCALE_FACTOR against the decimals it must cancel.

    A vault leg converts shares to its asset, so that side counts the *asset's* decimals,
    and SCALE_FACTOR also carries the ratio of the two conversion samples.
    """
    oracle = market.oracle
    feeds = oracle.feeds
    base_vault, quote_vault = _vault(market, "base"), _vault(market, "quote")
    coll_path = (
        f"/oracle/vaults/{base_vault[0]}/asset_decimals"
        if base_vault
        else "/collateral_token/decimals"
    )
    loan_path = (
        f"/oracle/vaults/{quote_vault[0]}/asset_decimals" if quote_vault else "/loan_token/decimals"
    )
    paths = [
        "/oracle/scale_factor",
        coll_path,
        loan_path,
        *(f"/oracle/feeds/{i}/decimals" for i in range(len(feeds))),
        *(f"/oracle/vaults/{i}/conversion_sample" for i in range(len(oracle.vaults))),
    ]
    coll_value = _value(
        base_vault[1].asset_decimals if base_vault else market.collateral_token.decimals
    )
    loan_value = _value(
        quote_vault[1].asset_decimals if quote_vault else market.loan_token.decimals
    )
    values = [
        _value(oracle.scale_factor),
        coll_value,
        loan_value,
        *(_value(f.decimals) for f in feeds),
    ]
    if any(v is None for v in values):
        reason = "a decimals value or SCALE_FACTOR is unknown"
        return [], [Unevaluated(rule=SCALE_MISMATCH.id, reason=reason, evidence=paths)]
    base = sum(int(str(_value(f.decimals))) for f in feeds if f.role.startswith("base"))
    quote = sum(int(str(_value(f.decimals))) for f in feeds if f.role.startswith("quote"))
    coll, loan = int(str(coll_value)), int(str(loan_value))
    base_sample = int(base_vault[1].conversion_sample) if base_vault else 1
    quote_sample = int(quote_vault[1].conversion_sample) if quote_vault else 1
    exponent = 36 + loan + quote - coll - base
    actual = int(str(_value(oracle.scale_factor)))
    # expected = 10^exponent * quote_sample / base_sample, compared without dividing.
    if exponent >= 0 and base_sample > 0 and actual * base_sample == 10**exponent * quote_sample:
        return [], []
    formula = f"36 + {loan} + {quote} - {coll} - {base}"
    expected = f"10^{exponent} ({formula})"
    if (base_sample, quote_sample) != (1, 1):
        expected += f" x {quote_sample} / {base_sample}"
    actual_power = _power_of_ten(actual)
    shown_actual = f"10^{actual_power}" if actual_power is not None else str(actual)
    sample_power = _power_of_ten(base_sample) if quote_sample == 1 else None
    if actual_power is not None and sample_power is not None:
        factor = f"10^{actual_power - exponent + sample_power}"
    else:
        factor = "not a power of ten"
    finding = fire(
        SCALE_MISMATCH,
        market.oracle.address,
        paths,
        actual=shown_actual,
        expected=expected,
        factor=factor,
    )
    return [finding], []


@dataclass
class _Walk:
    end: str
    pegs: list[tuple[str, str, list[str]]]
    inverted: list[Finding]


def _walk(start: str, start_path: str, steps: list[tuple[Feed, str, list[str]]]) -> _Walk:
    held, held_path = start, start_path
    pegs: list[tuple[str, str, list[str]]] = []
    for feed, path, (left, right) in steps:
        if _norm(held) == _norm(left):
            held, held_path = right, f"{path}/description"
            continue
        if _norm(held) == _norm(right):
            finding = fire(
                INVERTED_FEED,
                feed.address,
                [held_path, f"{path}/description"],
                leg=f"{feed.role} {feed.address}",
                feed_pair=f"{left} / {right}",
                holding=held,
            )
            return _Walk(held, pegs, [finding])
        pegs.append((held, left, [held_path, f"{path}/description"]))
        held, held_path = right, f"{path}/description"
    return _Walk(held, pegs, [])


def _chain(market: Market, legs: list[Leg]) -> tuple[list[Finding], list[Unevaluated]]:
    """Follow the units from collateral to loan token through every feed."""
    # A vault leg converts shares to its asset, so that side's walk starts from the asset.
    starts: dict[str, tuple[object | None, str]] = {}
    for side, token, token_path in (
        ("base", market.collateral_token, "/collateral_token/symbol"),
        ("quote", market.loan_token, "/loan_token/symbol"),
    ):
        vault = _vault(market, side)
        if vault:
            path = f"/oracle/vaults/{vault[0]}/asset_symbol"
            starts[side] = (_value(vault[1].asset_symbol), path)
        else:
            starts[side] = (_value(token.symbol), token_path)
    (collateral, collateral_path), (loan, loan_path) = starts["base"], starts["quote"]
    paths = [collateral_path, loan_path, "/oracle/feeds"]
    feed_legs = legs[len(market.oracle.vaults) :]
    reason = None
    if collateral is None or loan is None:
        reason = "a token symbol is unknown"
    elif any(leg.pair is None for leg in feed_legs):
        unnamed = ", ".join(leg.role for leg in feed_legs if leg.pair is None)
        reason = f"the description of {unnamed} does not name a pair"
    if reason is not None:
        return [], [
            Unevaluated(rule=rule.id, reason=reason, evidence=paths)
            for rule in (IMPLICIT_PEG, INVERTED_FEED)
        ]
    sides: dict[str, list[tuple[Feed, str, list[str]]]] = {}
    for side in ("base", "quote"):
        sides[side] = [
            (feed, f"/oracle/feeds/{i}", leg.pair)
            for i, (feed, leg) in enumerate(zip(market.oracle.feeds, feed_legs, strict=True))
            if feed.role.startswith(side) and leg.pair is not None
        ]
    base = _walk(str(collateral), collateral_path, sides["base"])
    quote = _walk(str(loan), loan_path, sides["quote"])
    if base.inverted or quote.inverted:
        return base.inverted + quote.inverted, []
    pegs = base.pegs + quote.pegs
    if _norm(base.end) != _norm(quote.end):
        # Name the token first when one side has no feed: that token is what can depeg.
        ends = (quote.end, base.end) if not sides["quote"] else (base.end, quote.end)
        pegs.append((*ends, [collateral_path, loan_path]))
    findings = [
        fire(IMPLICIT_PEG, f"{a} = {b}", evidence, from_asset=a, to_asset=b)
        for a, b, evidence in pegs
    ]
    return findings, []


def _heartbeat(market: Market, limits: Limits) -> tuple[list[Finding], list[Unevaluated]]:
    """A stated heartbeat against the limit, or else the measured gaps against limit + grace."""
    findings: list[Finding] = []
    unknown: list[str] = []
    for i, feed in enumerate(market.oracle.feeds):
        stated_path = f"/oracle/feeds/{i}/heartbeat_seconds"
        gaps_path = f"/oracle/feeds/{i}/update_gaps"
        stated = _value(feed.heartbeat_seconds)
        gaps = feed.update_gaps.value if feed.update_gaps.status == "ok" else None
        if stated is not None:
            seconds, limit, path = int(str(stated)), limits.max_heartbeat_seconds, stated_path
            basis = "may go"
        elif gaps is not None:
            seconds, path = gaps.max_seconds, gaps_path
            limit = limits.max_heartbeat_seconds + limits.update_gap_grace_seconds
            basis = f"went, within its last {len(gaps.gaps_seconds) + 1} rounds,"
        else:
            unknown += [stated_path, gaps_path]
            continue
        if seconds > limit:
            findings.append(
                fire(
                    HEARTBEAT,
                    feed.address,
                    [path, f"/oracle/feeds/{i}/description"],
                    leg=f"{feed.role} {feed.address}",
                    description=_value(feed.description),
                    basis=basis,
                    heartbeat=seconds,
                    limit=limit,
                )
            )
    if not unknown:
        return findings, []
    reason = (
        "the heartbeat is not stored on chain, and the feed serves no round history to "
        "measure update gaps from"
    )
    return findings, [Unevaluated(rule=HEARTBEAT.id, reason=reason, evidence=unknown)]


def _amount(raw: int, token: Token) -> str:
    symbol = _value(token.symbol) or token.address
    decimals = _value(token.decimals)
    if decimals is None:
        return f"{raw} base units of {symbol}"
    return f"{raw // 10 ** int(str(decimals)):,} {symbol}"


def _pool(
    market: Market, legs: list[Leg], limits: Limits
) -> tuple[list[Finding], list[Unevaluated]]:
    """A pool-priced leg's PT reserve, valued at the market's own price, against the borrow.

    After maturity the oracle no longer reads the pool, so a matured PT is not checked.
    """
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []
    priced = {leg.source for leg in legs if leg.category == "pool_price"}
    for i, feed in enumerate(market.oracle.feeds):
        source = f"/oracle/feeds/{i}"
        if source not in priced:
            continue
        paths = [f"{source}/pool", "/oracle/price", "/state/total_borrow_assets"]

        def skip(reason: str, evidence: list[str] = paths) -> None:
            unevaluated.append(
                Unevaluated(rule=POOL_LIQUIDITY.id, reason=reason, evidence=evidence)
            )

        pool = feed.pool.value if feed.pool.status == "ok" else None
        if pool is None:
            skip(f"the pool behind the feed was not read: {feed.pool.reason}", [f"{source}/pool"])
            continue
        if pool.expired:
            continue
        price, borrow = _value(market.oracle.price), _value(market.state.total_borrow_assets)
        if price is None or borrow is None:
            skip("the oracle price or the market's borrow is unknown")
            continue
        if pool.pt != market.collateral_token.address:
            skip(
                "the pool's PT is not the market's collateral, so the market's price does "
                "not value its reserve",
                [f"{source}/pool", "/collateral_token/address"],
            )
            continue
        liquidity = int(pool.pt_reserve) * int(str(price)) // 10**36
        owed = int(str(borrow))
        if liquidity < limits.min_pool_liquidity_multiple * owed:
            findings.append(
                fire(
                    POOL_LIQUIDITY,
                    pool.market,
                    paths,
                    leg=f"{feed.role} {feed.address}",
                    liquidity=_amount(liquidity, market.loan_token),
                    multiple=limits.min_pool_liquidity_multiple,
                    borrow=_amount(owed, market.loan_token),
                )
            )
    return findings, unevaluated


def check_oracle(market: Market, limits: Limits | None = None) -> OracleReport:
    """Classify the market's oracle and apply every rule in ``RULES``. Pure and offline."""
    limits = limits or Limits()
    oracle = market.oracle
    legs = _legs(market)
    classification = _classification(market, legs)
    findings: list[Finding] = []
    unevaluated: list[Unevaluated] = []

    def add(result: tuple[list[Finding], list[Unevaluated]]) -> None:
        findings.extend(result[0])
        unevaluated.extend(result[1])

    if oracle.kind == "unknown":
        reason = "the oracle is not a MorphoChainlinkOracle V1 or V2"
        findings.append(fire(UNKNOWN_SOURCE, oracle.address, ["/oracle/kind"], reason=reason))
    elif classification == "fixed_price":
        findings.append(
            fire(
                FIXED,
                oracle.address,
                ["/oracle/fixed_price", "/oracle/scale_factor"],
                scale_factor=_value(oracle.scale_factor),
                collateral=_value(market.collateral_token.symbol)
                or market.collateral_token.address,
                loan=_value(market.loan_token.symbol) or market.loan_token.address,
            )
        )
        add(_scale(market))
    else:
        for leg in legs:
            if leg.category == "unknown":
                findings.append(
                    fire(
                        UNKNOWN_SOURCE,
                        leg.source,
                        [leg.source],
                        reason=f"{leg.role}: {leg.reason}",
                    )
                )
            elif leg.category == "exchange_rate":
                findings.append(_exchange_rate(market, leg))
        add(_chain(market, legs))
        add(_scale(market))
        add(_heartbeat(market, limits))
        add(_pool(market, legs, limits))

    return OracleReport(
        chain_id=market.chain_id,
        block=market.block,
        market_id=market.market_id,
        oracle=oracle.address,
        classification=classification,
        legs=legs,
        findings=findings,
        unevaluated=unevaluated,
    )


def _exchange_rate(market: Market, leg: Leg) -> Finding:
    if leg.source.startswith("/oracle/vaults/"):
        vault = market.oracle.vaults[int(leg.source.rsplit("/", 1)[1])]
        asset = (
            _value(market.collateral_token.symbol)
            if vault.address == market.collateral_token.address
            else vault.address
        )
        return fire(
            EXCHANGE_RATE,
            vault.address,
            [leg.source + "/convert_to_assets"],
            leg=f"{leg.role} {vault.address}",
            asset=asset,
            source="ERC-4626 convertToAssets",
        )
    feed = market.oracle.feeds[int(leg.source.rsplit("/", 1)[1])]
    return fire(
        EXCHANGE_RATE,
        feed.address,
        [leg.source + "/description"],
        leg=f"{leg.role} {feed.address}",
        asset=leg.pair[0] if leg.pair else _value(market.collateral_token.symbol),
        source=_value(feed.description),
    )
