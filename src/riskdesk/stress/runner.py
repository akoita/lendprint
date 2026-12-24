"""Apply one scenario to one market on a fork and liquidate what can be liquidated.

The liquidator is simple and rational. It takes borrowers from the largest debt down. For
each unhealthy one it repays the whole debt if the collateral covers it with the
incentive, otherwise it seizes all the collateral. It sells what it seized on Uniswap v3,
through the best direct pool or one hop, in the same fork, so each sale moves the price
the next one gets. If the sale returns less than it repaid, it undoes the liquidation and
tries a half, a quarter and an eighth of the position, and leaves what does not pay. It
stops selling into a pool once that pool's price has halved: what it could not sell counts
for nothing. The scenario's price fall is applied to the oracle and to the pools: another
account sells collateral into every pool until its price has fallen as far.

Every amount in a result is in base units of its token and comes from the fork: an event,
a balance or a storage read. Nothing is estimated from a formula except the shortfall of
positions nobody liquidated, which is their debt minus their collateral at the new price.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any

from riskdesk.adapters.evm import encode_args, keccak256
from riskdesk.adapters.jsonrpc import RpcError
from riskdesk.adapters.market_quote import FEES, UNISWAP_V3
from riskdesk.adapters.morpho import (
    MORPHO_BLUE,
    VIRTUAL_ASSETS,
    VIRTUAL_SHARES,
    WAD,
    ZERO,
)
from riskdesk.checks.exit import liquidation_incentive_factor
from riskdesk.stress.fork import (
    ForkEngine,
    TransactionReverted,
    calldata,
    constant_oracle,
)
from riskdesk.stress.scenario import Scenario

RESULT_VERSION = "1.0.0"
ORACLE_PRICE_SCALE = 10**36
#: Uniswap v3 SwapRouter02 per chain.
SWAP_ROUTER = {
    1: "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45",
    8453: "0x2626664c2603336e57b271c5c0b26f421741e481",
}
#: The liquidator: an address with no key anywhere. The fork impersonates it.
LIQUIDATOR = "0x00000000000000000000000000000000000c0ffe"
#: The rest of the market: it sells collateral until each pool shows the scenario's price.
SELLER = "0x000000000000000000000000000000000005e11e"
#: Storage slot of ``liquidity`` in a Uniswap v3 pool.
POOL_LIQUIDITY_SLOT = 4
MAX_UINT = 2**256 - 1
#: The liquidator tries the whole position, then a half, a quarter and an eighth of it.
PARTS = (1, 2, 4, 8)
#: The liquidator stops selling into a pool once the pool's price has halved. The square
#: root price then stands at 7071/10000 of its start, or 14142/10000 the other way round.
#: Without a limit a sale into an empty pool walks every tick down to the last one.
SQRT_LIMIT_DOWN = (7_071, 10_000)
SQRT_LIMIT_UP = (14_142, 10_000)

PARAMS = "(address,address,address,address,uint256)"
MARKET = ["uint128", "uint128", "uint128", "uint128", "uint128", "uint128"]
LIQUIDATE = (
    "0x"
    + keccak256(b"Liquidate(bytes32,address,address,uint256,uint256,uint256,uint256,uint256)").hex()
)
SWAP = "exactInputSingle((address,address,uint24,address,uint256,uint256,uint160))"
QUOTE = "quoteExactInputSingle((address,address,uint256,uint24,uint160))"


def _mul_div_up(x: int, y: int, d: int) -> int:
    return (x * y + d - 1) // d


def to_assets_up(shares: int, total_assets: int, total_shares: int) -> int:
    return _mul_div_up(shares, total_assets + VIRTUAL_ASSETS, total_shares + VIRTUAL_SHARES)


def to_assets_down(shares: int, total_assets: int, total_shares: int) -> int:
    return shares * (total_assets + VIRTUAL_ASSETS) // (total_shares + VIRTUAL_SHARES)


def bps(amount: int, whole: int) -> str:
    """``amount`` in basis points of ``whole``, two decimals, rounded down."""
    hundredths = amount * 1_000_000 // whole if whole else 0
    return f"{hundredths // 100}.{hundredths % 100:02d}"


@dataclass(frozen=True)
class Pool:
    address: str
    token_in: str
    token_out: str
    fee: int


@dataclass
class _State:
    supply_assets: int
    supply_shares: int
    borrow_assets: int
    borrow_shares: int


class Runner:
    """One market on one fork. ``run`` applies a scenario; use a fresh fork per scenario."""

    def __init__(self, fork: ForkEngine, chain_id: int, market_id: str):
        if chain_id not in MORPHO_BLUE or chain_id not in SWAP_ROUTER:
            raise ValueError(f"the stress runner does not know chain {chain_id}")
        self.fork = fork
        self.chain_id = chain_id
        self.market_id = market_id.lower()
        self.morpho = MORPHO_BLUE[chain_id]
        self.factory, self.quoter, self.hubs = UNISWAP_V3[chain_id]
        self.router = SWAP_ROUTER[chain_id]
        params = fork.call(
            self.morpho,
            "idToMarketParams(bytes32)",
            ["address", "address", "address", "address", "uint256"],
            [self.market_id],
        )
        if params[0] == ZERO and params[4] == 0:
            raise LookupError(f"market {self.market_id} does not exist on chain {chain_id}")
        self.params = params
        self.loan, self.collateral, self.oracle = (str(v) for v in params[:3])
        self.lltv = int(str(params[4]))
        self.incentive = liquidation_incentive_factor(self.lltv)

    # ------------------------------------------------------------------ reads

    def _state(self) -> _State:
        v = [
            int(str(x))
            for x in self.fork.call(self.morpho, "market(bytes32)", MARKET, [self.market_id])
        ]
        return _State(v[0], v[1], v[2], v[3])

    def _position(self, account: str) -> tuple[int, int, int]:
        """Supply shares, borrow shares and collateral of ``account``."""
        v = self.fork.call(
            self.morpho,
            "position(bytes32,address)",
            ["uint256", "uint128", "uint128"],
            [self.market_id, account],
        )
        return int(str(v[0])), int(str(v[1])), int(str(v[2]))

    def _balance(self, token: str, holder: str) -> int:
        return int(str(self.fork.call(token, "balanceOf(address)", ["uint256"], [holder])[0]))

    def _pools(self) -> list[Pool]:
        hubs = [hub for hub in self.hubs if hub not in (self.collateral, self.loan)]
        pairs = [(self.collateral, self.loan)]
        for hub in hubs:
            pairs += [(self.collateral, hub), (hub, self.loan)]
        pools = []
        for token_in, token_out in pairs:
            for fee in FEES:
                found = self.fork.call(
                    self.factory,
                    "getPool(address,address,uint24)",
                    ["address"],
                    [token_in, token_out, fee],
                )[0]
                if found != ZERO:
                    pools.append(Pool(str(found), token_in, token_out, fee))
        return pools

    def _limit(self, pool: Pool) -> int:
        """The square root price where a sale into ``pool`` stops: half today's price."""
        current = int(str(self.fork.call(pool.address, "slot0()", ["uint160"])[0]))
        token0_in = int(pool.token_in, 16) < int(pool.token_out, 16)
        times, over = SQRT_LIMIT_DOWN if token0_in else SQRT_LIMIT_UP
        return current * times // over

    def _quote(self, pool: Pool, amount: int) -> int:
        """What ``pool`` pays for ``amount``, or for the part it takes before its limit."""
        answer = self.fork.try_call(
            self.quoter,
            QUOTE,
            ["uint256"],
            [pool.token_in, pool.token_out, amount, pool.fee, self._limit(pool)],
        )
        return int(str(answer[0])) if answer else 0

    def _route(self, pools: list[Pool], amount: int) -> list[Pool]:
        """The pools that return the most loan token for ``amount`` of collateral, or []."""
        best: tuple[int, list[Pool]] = (0, [])
        for first in pools:
            if first.token_in != self.collateral:
                continue
            out = self._quote(first, amount)
            if not out:
                continue
            if first.token_out == self.loan:
                routes = [(out, [first])]
            else:
                routes = [
                    (self._quote(second, out), [first, second])
                    for second in pools
                    if second.token_in == first.token_out and second.token_out == self.loan
                ]
            for got, route in routes:
                if got > best[0]:
                    best = (got, route)
        return best[1]

    # ----------------------------------------------------------------- shocks

    def _move_pools(self, pools: list[Pool], change_bps: int) -> list[dict[str, Any]]:
        """Sell collateral into every pool that buys it until its price fell by the change.

        The sale is a real swap on the fork, so the pool ends with the liquidity it truly
        has at the new price. A pool that refuses the swap is reported with
        ``moved: false`` and the liquidator does not use it.
        """
        buying = [pool for pool in pools if pool.token_in == self.collateral]
        if not change_bps or not buying:
            return []
        fork = self.fork
        supply = int(str(fork.call(self.collateral, "totalSupply()", ["uint256"])[0]))
        fork.set_eth(SELLER, 10**24)
        fork.deal(self.collateral, SELLER, supply)
        approve = calldata("approve(address,uint256)", [self.router, MAX_UINT])
        fork.send(SELLER, self.collateral, approve, "approve")
        # Square root of the price ratio, to nine decimals.
        root = isqrt((10_000 + change_bps) * 10**14)
        moved = []
        for pool in buying:
            before = int(str(fork.call(pool.address, "slot0()", ["uint160"])[0]))
            token0_in = int(pool.token_in, 16) < int(pool.token_out, 16)
            target = before * root // 10**9 if token0_in else before * 10**9 // root
            data = calldata(
                SWAP, [pool.token_in, pool.token_out, pool.fee, SELLER, supply, 0, target]
            )
            try:
                fork.send(SELLER, self.router, data, "price move")
                after = int(str(fork.call(pool.address, "slot0()", ["uint160"])[0]))
            except TransactionReverted:
                after = before
            moved.append(
                {
                    "pool": pool.address,
                    "sqrt_price_before": str(before),
                    "sqrt_price_after": str(after),
                    "moved": after == target,
                }
            )
        return moved

    def _cut_liquidity(self, pools: list[Pool], bps: int) -> list[dict[str, str]]:
        cut = []
        for pool in pools:
            stored = self.fork.storage(pool.address, POOL_LIQUIDITY_SLOT)
            stated = int(str(self.fork.call(pool.address, "liquidity()", ["uint128"])[0]))
            if stored != stated:
                raise RpcError(f"pool {pool.address} does not keep its liquidity in slot 4")
            after = stored * bps // 10_000
            self.fork.set_storage(pool.address, POOL_LIQUIDITY_SLOT, after)
            cut.append(
                {
                    "pool": pool.address,
                    "liquidity_before": str(stored),
                    "liquidity_after": str(after),
                }
            )
        return cut

    def _liquidate(self, borrower: str, seized: int, repaid_shares: int) -> dict[str, int]:
        """Send ``Morpho.liquidate`` and return the amounts of its ``Liquidate`` event."""
        data = calldata(
            f"liquidate({PARAMS},address,uint256,uint256,bytes)",
            [*self.params, borrower, seized, repaid_shares, 9 * 32],
            tail=encode_args(["uint256"], [0]),
        )
        receipt = self.fork.send(LIQUIDATOR, self.morpho, data, "liquidate")
        logs = receipt.get("logs")
        assert isinstance(logs, list)
        for log in logs:
            if log["topics"][0] == LIQUIDATE and log["topics"][1] == self.market_id:
                words = [int(log["data"][2:][64 * i : 64 * (i + 1)], 16) for i in range(5)]
                return {
                    "repaid_assets": words[0],
                    "repaid_shares": words[1],
                    "seized_assets": words[2],
                    "bad_debt_assets": words[3],
                }
        raise RpcError("the liquidation emitted no Liquidate event")

    def _sell(self, route: list[Pool], amount: int) -> int:
        """Swap ``amount`` of collateral along ``route``; return the loan token received.

        A pool that reaches its price limit takes only part of the amount. What it does
        not take stays with the liquidator and counts for nothing.
        """
        before = self._balance(self.loan, LIQUIDATOR)
        for pool in route:
            held = self._balance(pool.token_out, LIQUIDATOR)
            data = calldata(
                SWAP,
                [pool.token_in, pool.token_out, pool.fee, LIQUIDATOR, amount, 0, self._limit(pool)],
            )
            self.fork.send(LIQUIDATOR, self.router, data, "swap")
            amount = self._balance(pool.token_out, LIQUIDATOR) - held
        return self._balance(self.loan, LIQUIDATOR) - before

    def _attempt(
        self, borrower: str, seized: int, repaid_shares: int, pools: list[Pool]
    ) -> tuple[dict[str, Any] | None, str]:
        """Liquidate and sell. The amounts if it paid; else None, the reason, and no trace."""
        fork = self.fork
        snapshot = fork.snapshot()
        try:
            event = self._liquidate(borrower, seized, repaid_shares)
        except TransactionReverted as exc:
            fork.revert(snapshot)
            return None, f"the liquidation failed: {exc}"
        route = self._route(pools, event["seized_assets"])
        if not route:
            fork.revert(snapshot)
            return None, "no Uniswap v3 pool, direct or through one hop, buys the collateral"
        try:
            proceeds = self._sell(route, event["seized_assets"])
        except TransactionReverted as exc:
            fork.revert(snapshot)
            return None, f"the sale failed: {exc}"
        if proceeds < event["repaid_assets"]:
            fork.revert(snapshot)
            return None, (
                f"selling the {event['seized_assets']} seized returns {proceeds}, "
                f"less than the {event['repaid_assets']} repaid"
            )
        return {
            **{name: str(amount) for name, amount in event.items()},
            "sale_proceeds": str(proceeds),
            "profit": str(proceeds - event["repaid_assets"]),
            "route": [{"pool": p.address, "fee": p.fee, "token_out": p.token_out} for p in route],
        }, ""

    # -------------------------------------------------------------------- run

    def run(self, scenario: Scenario, borrowers: list[str], vaults: list[str]) -> dict[str, Any]:
        fork = self.fork
        price_before = int(str(fork.call(self.oracle, "price()", ["uint256"])[0]))
        price_after = price_before * (10_000 + scenario.price_change_bps) // 10_000
        pools = self._pools()
        accrue = calldata(f"accrueInterest({PARAMS})", self.params)

        fork.set_eth(LIQUIDATOR, 10**24)
        fork.send(LIQUIDATOR, self.morpho, accrue, "accrueInterest")
        start = self._state()
        vault_before = {
            vault: to_assets_down(
                self._position(vault)[0], start.supply_assets, start.supply_shares
            )
            for vault in vaults
        }

        if scenario.feed_frozen_hours:
            fork.skip(scenario.feed_frozen_hours * 3_600)
            fork.send(LIQUIDATOR, self.morpho, accrue, "accrueInterest")
        fork.set_code(self.oracle, constant_oracle(price_after))
        moved = self._move_pools(pools, scenario.price_change_bps)
        stuck = {item["pool"] for item in moved if not item["moved"]}
        pools = [pool for pool in pools if pool.address not in stuck]
        cut = (
            self._cut_liquidity(pools, scenario.exit_liquidity_bps)
            if scenario.exit_liquidity_bps < 10_000
            else []
        )

        shocked = self._state()
        fork.deal(self.loan, LIQUIDATOR, 2 * shocked.borrow_assets + 1)
        approve = "approve(address,uint256)"
        fork.send(LIQUIDATOR, self.loan, calldata(approve, [self.morpho, MAX_UINT]), "approve")
        for token in sorted({self.collateral, *(pool.token_in for pool in pools)}):
            fork.send(LIQUIDATOR, token, calldata(approve, [self.router, MAX_UINT]), "approve")

        open_positions = []
        for borrower in borrowers:
            _, shares, collateral = self._position(borrower)
            if shares:
                debt = to_assets_up(shares, shocked.borrow_assets, shocked.borrow_shares)
                open_positions.append((debt, borrower))
        open_positions.sort(key=lambda item: (-item[0], item[1]))

        liquidations: list[dict[str, Any]] = []
        left: list[dict[str, Any]] = []
        healthy = 0
        for _, borrower in open_positions:
            state = self._state()
            _, shares, collateral = self._position(borrower)
            debt = to_assets_up(shares, state.borrow_assets, state.borrow_shares)
            value = collateral * price_after // ORACLE_PRICE_SCALE
            if value * self.lltv // WAD >= debt:
                healthy += 1
                continue
            position = {
                "borrower": borrower,
                "debt": str(debt),
                "collateral": str(collateral),
                "collateral_value": str(value),
            }
            # Collateral needed to repay every share, as Morpho computes it.
            needed = (
                to_assets_down(shares, state.borrow_assets, state.borrow_shares)
                * self.incentive
                // WAD
                * ORACLE_PRICE_SCALE
                // price_after
            )
            reason = ""
            for part in PARTS:
                if part == 1 and needed <= collateral:
                    seized, repaid_shares = 0, shares
                else:
                    seized, repaid_shares = min(needed, collateral) // part, 0
                done, why = self._attempt(borrower, seized, repaid_shares, pools)
                reason = reason or why
                if done:
                    liquidations.append({**position, "part": f"1/{part}", **done})
                    break
            _, shares, collateral = self._position(borrower)
            if not shares:
                continue
            state = self._state()
            debt = to_assets_up(shares, state.borrow_assets, state.borrow_shares)
            value = collateral * price_after // ORACLE_PRICE_SCALE
            left.append(
                {
                    "borrower": borrower,
                    "debt": str(debt),
                    "collateral": str(collateral),
                    "collateral_value": str(value),
                    "shortfall": str(max(0, debt - value)),
                    "reason": reason,
                }
            )
        end = self._state()
        realised = sum(int(item["bad_debt_assets"]) for item in liquidations)
        unrealised = sum(int(item["shortfall"]) for item in left)

        vault_results = []
        for vault in vaults:
            after = to_assets_down(self._position(vault)[0], end.supply_assets, end.supply_shares)
            before = vault_before[vault]
            # Its part of each loss, in proportion to what it supplied before the shock.
            owned = Fraction(before, start.supply_assets) if start.supply_assets else Fraction(0)
            written_off, pending = int(realised * owned), int(unrealised * owned)
            vault_results.append(
                {
                    "vault": vault,
                    "supplied_before": str(before),
                    # After the run: interest accrued, less the bad debt written off.
                    "supplied_after": str(after),
                    "share_of_bad_debt_realised": str(written_off),
                    "share_of_shortfall_unrealised": str(pending),
                    "loss": str(written_off + pending),
                    "loss_bps_of_supplied": bps(written_off + pending, before),
                }
            )
        return {
            "result_version": RESULT_VERSION,
            "chain_id": self.chain_id,
            "fork_block": fork.block,
            "market_id": self.market_id,
            "loan_token": self.loan,
            "collateral_token": self.collateral,
            "oracle": self.oracle,
            "lltv": str(self.lltv),
            "liquidation_incentive_factor": str(self.incentive),
            "scenario": {**scenario.model_dump(), "sha256": scenario.digest()},
            "oracle_price_before": str(price_before),
            "oracle_price_after": str(price_after),
            "pools": [
                {"pool": p.address, "token_in": p.token_in, "token_out": p.token_out, "fee": p.fee}
                for p in pools
            ],
            "pool_prices": moved,
            "liquidity_cut": cut,
            "before": {
                "supply_assets": str(start.supply_assets),
                "borrow_assets": str(start.borrow_assets),
                "supply_shares": str(start.supply_shares),
                "borrow_shares": str(start.borrow_shares),
                "open_positions": len(open_positions),
            },
            "after": {
                "supply_assets": str(end.supply_assets),
                "borrow_assets": str(end.borrow_assets),
            },
            "totals": {
                "positions_healthy": healthy,
                "positions_closed": len(open_positions) - healthy - len(left),
                "liquidations": len(liquidations),
                "positions_left_unhealthy": len(left),
                "collateral_liquidated": str(sum(int(i["seized_assets"]) for i in liquidations)),
                "debt_repaid": str(sum(int(i["repaid_assets"]) for i in liquidations)),
                "bad_debt_realised": str(realised),
                "shortfall_unrealised": str(unrealised),
                "bad_debt_total": str(realised + unrealised),
                "bad_debt_total_bps_of_supply": bps(realised + unrealised, start.supply_assets),
                "liquidator_profit": str(sum(int(i["profit"]) for i in liquidations)),
            },
            "liquidations": liquidations,
            "left_unhealthy": left,
            "vaults": vault_results,
        }
