"""Quote the sale of a market's collateral for its loan token into a ``MarketQuote``.

A liquidator repays debt, seizes collateral and sells it. The reader asks what that sale
returns at the pinned block, for sales worth stated shares of the market's borrow at the
oracle's price. It quotes Uniswap v3 only: every direct pool of the pair, and one hop
through each hub token. The best answer per size is kept with the pools it used.

A pool that cannot fill a sale makes the quoter revert: that route has no answer. When no
route answers, the quote has no amount, and the check reports it as not measured.
"""

from __future__ import annotations

from riskdesk.adapters.evm import EvmReader, Read
from riskdesk.adapters.morpho import MORPHO_BLUE, ZERO, evidence, observed
from riskdesk.schema.market_config import MarketQuote, Pool, SaleQuote, Swap

#: Uniswap v3 per chain: factory, QuoterV2, and the tokens a one-hop route may pass through.
UNISWAP_V3: dict[int, tuple[str, str, tuple[str, ...]]] = {
    1: (
        "0x1f98431c8ad98523631ae4a59f267346ea31f984",
        "0x61ffe014ba17989e743c5f6cb21bf9697530b21e",
        (
            "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",  # WETH
            "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",  # USDC
            "0xdac17f958d2ee523a2206206994597c13d831ec7",  # USDT
            "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599",  # WBTC
        ),
    ),
    8453: (
        "0x33128a8fc17869897dce68ed026d694621f6fdfd",
        "0x3d4e44eb1374240ce5f1b871ab261cd16335b76a",
        (
            "0x4200000000000000000000000000000000000006",  # WETH
            "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",  # USDC
            "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf",  # cbBTC
        ),
    ),
}
FEES = (100, 500, 3_000, 10_000)
#: Sale sizes: the oracle value of the collateral sold, in basis points of the borrow.
SIZES_BPS = (10, 100, 1_000)
ORACLE_PRICE_SCALE = 10**36

GET_POOL = "getPool(address,address,uint24)"
QUOTE = "quoteExactInputSingle((address,address,uint256,uint24,uint160))"
QUOTE_OUTPUTS = ["uint256", "uint160", "uint32", "uint256"]


def _pools(evm: EvmReader, factory: str, pairs: list[tuple[str, str]]) -> list[Pool]:
    asked = [(a, b, fee) for a, b in pairs for fee in FEES]
    reads = evm.calls(factory, GET_POOL, ["address"], asked)
    return [
        Pool(address=str(read.values[0]), token_in=a, token_out=b, fee=fee)
        for (a, b, fee), read in zip(asked, reads, strict=True)
        if read.values and read.values[0] != ZERO
    ]


def _quote(evm: EvmReader, quoter: str, asked: list[tuple[Pool, int]]) -> list[Swap | None]:
    """One quote per pool and amount; ``None`` where the quoter reverted or sold for nothing."""
    reads: list[Read] = evm.calls(
        quoter,
        QUOTE,
        QUOTE_OUTPUTS,
        [(pool.token_in, pool.token_out, amount, pool.fee, 0) for pool, amount in asked],
    )
    swaps: list[Swap | None] = []
    for (pool, amount), read in zip(asked, reads, strict=True):
        out = int(str(read.values[0])) if read.values else 0
        swaps.append(
            Swap(
                pool=pool.address,
                token_in=pool.token_in,
                token_out=pool.token_out,
                fee=pool.fee,
                amount_in=str(amount),
                amount_out=str(out),
                evidence=[evidence(read)],
            )
            if out
            else None
        )
    return swaps


def _best(swaps: list[Swap | None]) -> Swap | None:
    found = [swap for swap in swaps if swap is not None]
    return max(found, key=lambda swap: int(swap.amount_out)) if found else None


def read_market_quote(evm: EvmReader, market_id: str) -> MarketQuote:
    if evm.chain_id not in UNISWAP_V3:
        raise ValueError(f"no Uniswap v3 deployment known for chain {evm.chain_id}")
    factory, quoter, hub_tokens = UNISWAP_V3[evm.chain_id]
    morpho = MORPHO_BLUE[evm.chain_id]
    market_id = market_id.lower()
    params = evm.call(
        morpho,
        "idToMarketParams(bytes32)",
        ["address", "address", "address", "address", "uint256"],
        [market_id],
    )
    if not params.values or (params.values[0] == ZERO and params.values[4] == 0):
        raise LookupError(f"market {market_id} does not exist on chain {evm.chain_id}")
    loan, collateral, oracle = (str(v) for v in params.values[:3])
    state = evm.call(
        morpho,
        "market(bytes32)",
        ["uint128", "uint128", "uint128", "uint128", "uint128", "uint128"],
        [market_id],
    )
    borrow = observed(state, lambda v: str(v[2]))
    price = observed(evm.call(oracle, "price()", ["uint256"]), lambda v: str(v[0]))
    hubs = [hub for hub in hub_tokens if hub not in (collateral, loan)]

    pairs = [(collateral, loan)]
    for hub in hubs:
        pairs += [(collateral, hub), (hub, loan)]
    pools = _pools(evm, factory, pairs) if collateral != ZERO else []

    sizes: list[tuple[int, int, int]] = []  # size, collateral sold, its oracle value
    if borrow.value is not None and price.value is not None and int(price.value) > 0:
        for size in SIZES_BPS:
            value = int(borrow.value) * size // 10_000
            amount = value * ORACLE_PRICE_SCALE // int(price.value)
            if amount > 0:
                sizes.append((size, amount, value))

    first = [
        (pool, amount) for _, amount, _ in sizes for pool in pools if pool.token_in == collateral
    ]
    # The best first pool per size and token out; a hub's best amount is then sold on.
    reached: dict[tuple[int, str], Swap] = {}
    for (pool, amount), swap in zip(first, _quote(evm, quoter, first), strict=True):
        kept = reached.get((amount, pool.token_out))
        if swap and (kept is None or int(swap.amount_out) > int(kept.amount_out)):
            reached[(amount, pool.token_out)] = swap
    second = [
        (pool, int(swap.amount_out))
        for (_, token), swap in reached.items()
        if token != loan
        for pool in pools
        if pool.token_in == token and pool.token_out == loan
    ]
    onward: dict[tuple[str, int], list[Swap | None]] = {}
    for (pool, amount), swap in zip(second, _quote(evm, quoter, second), strict=True):
        onward.setdefault((pool.token_in, amount), []).append(swap)

    quotes = []
    for size, amount, value in sizes:
        routes: list[list[Swap]] = []
        for (sold, token), swap in reached.items():
            if sold != amount:
                continue
            if token == loan:
                routes.append([swap])
            else:
                last = _best(onward.get((token, int(swap.amount_out)), []))
                if last:
                    routes.append([swap, last])
        route = max(routes, key=lambda r: int(r[-1].amount_out)) if routes else []
        quotes.append(
            SaleQuote(
                size_bps=size,
                amount_in=str(amount),
                oracle_value=str(value),
                amount_out=route[-1].amount_out if route else None,
                route=route,
            )
        )
    return MarketQuote(
        chain_id=evm.chain_id,
        block=evm.block,
        market_id=market_id,
        collateral_token=collateral,
        loan_token=loan,
        factory=factory,
        quoter=quoter,
        hubs=hubs,
        total_borrow_assets=borrow,
        oracle_price=price,
        pools=pools,
        quotes=quotes,
    )
