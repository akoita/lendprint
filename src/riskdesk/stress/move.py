"""Make the agent's proposed deposit on a fork, then apply a stress scenario to the market.

The guard asks what happens to *this* deposit, not to the market in general. On a fork
of the block, an account with no key (``AGENT``) supplies the amount to the market. The
stress runner then applies the scenario with the agent counted as a supplier, as it
counts a vault. The answer is the agent's position afterwards: what it lost, what it can
withdraw at once, and how much of the market's debt the runner's liquidator could not
clear because selling the collateral did not pay.

Every amount comes from the fork. Nothing is sent anywhere but the fork.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any, ClassVar

from riskdesk.adapters.evm import EvmReader, Rpc, encode_args
from riskdesk.adapters.jsonrpc import CallReverted, RpcError
from riskdesk.adapters.morpho import MORPHO_BLUE
from riskdesk.stress.fork import Fork, ForkEngine, calldata
from riskdesk.stress.positions import read_borrowers
from riskdesk.stress.relay import SYSTEM_ACCOUNTS, Relay
from riskdesk.stress.revm_fork import RevmFork
from riskdesk.stress.runner import MAX_UINT, ORACLE_PRICE_SCALE, PARAMS, Runner, bps
from riskdesk.stress.scenario import Scenario

SIMULATION_VERSION = "1.0.0"
#: The agent on the fork: an address with no key anywhere. The fork impersonates it.
AGENT = "0x00000000000000000000000000000000000a6e47"


class Fresh:
    """A recording, with nothing recorded for accounts the recording never saw.

    A deposit simulated on a recording reads state the original run did not: the
    agent's balance, allowance and position, all keyed by an address that never held
    anything. Those reads answer empty, and ``unrecorded`` counts them, so a result says
    how much of it rested on that. A live node needs none of this.
    """

    EMPTY: ClassVar[dict[str, str]] = {
        "eth_getStorageAt": "0x" + "00" * 32,
        "eth_getBalance": "0x0",
        "eth_getTransactionCount": "0x0",
        "eth_getCode": "0x",
    }

    def __init__(self, inner: Rpc) -> None:
        self._inner = inner
        self.unrecorded = 0

    def call(self, method: str, params: list) -> object:
        try:
            return self._inner.call(method, params)
        except CallReverted:
            raise
        except RpcError as exc:
            if method in self.EMPTY and "not in the recording" in str(exc):
                # The EVM's own system accounts, which newer Anvil reads on every block,
                # are not the agent's reads: answered, not counted.
                if not (params and str(params[0]).lower() in SYSTEM_ACCOUNTS):
                    self.unrecorded += 1
                return self.EMPTY[method]
            raise

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        answers: list[object] = []
        for method, params in calls:
            try:
                answers.append(self.call(method, params))
            except CallReverted as exc:
                answers.append(exc)
        return answers


def _deposit(fork: ForkEngine, runner: Runner, amount: int) -> int:
    """Supply ``amount`` of the loan token as ``AGENT``; return the supply shares it got."""
    fork.set_eth(AGENT, 10**21)
    fork.deal(runner.loan, AGENT, amount)
    fork.send(
        AGENT,
        runner.loan,
        calldata("approve(address,uint256)", [runner.morpho, MAX_UINT]),
        "approve",
    )
    data = calldata(
        f"supply({PARAMS},uint256,uint256,address,bytes)",
        [*runner.params, amount, 0, AGENT, 5 * 32 + 4 * 32],
        tail=encode_args(["uint256"], [0]),
    )
    fork.send(AGENT, runner.morpho, data, "supply")
    shares, _, _ = runner._position(AGENT)
    if shares == 0:
        raise RpcError("the deposit gave the agent no supply shares")
    return shares


def simulate_move(
    upstream: Rpc,
    chain_id: int,
    block: int,
    market_id: str,
    amount: int,
    scenarios: Sequence[Scenario],
    engine: str = "revm",
    anvil: str | None = None,
    sim: str | None = None,
    log_step: int = 10_000,
) -> dict[str, Any]:
    """The agent's deposit of ``amount`` under each scenario, from one fork block."""
    if chain_id not in MORPHO_BLUE:
        raise ValueError(f"the fork simulation does not know chain {chain_id}")
    started = time.monotonic()
    source = upstream
    evm = EvmReader(source, chain_id, block)
    borrowers = read_borrowers(evm, MORPHO_BLUE[chain_id], market_id, step=log_step)
    outcomes = []
    with Relay(source) as relay:
        if engine == "revm":
            # One engine, one snapshot of the fork block, reverted after each scenario:
            # state read once serves every scenario.
            with RevmFork(relay.url, block, chain_id, sim) as warm:
                for scenario in scenarios:
                    base = warm.snapshot()
                    outcomes.append(_one(warm, chain_id, market_id, amount, scenario, borrowers))
                    warm.revert(base)
        else:
            for scenario in scenarios:
                with Fork(relay.url, block, anvil) as fork:
                    outcomes.append(_one(fork, chain_id, market_id, amount, scenario, borrowers))
        lost = relay.lost()
        if lost:
            raise RpcError(f"the fork got no answer for some requests: {lost}")
    return {
        "simulation_version": SIMULATION_VERSION,
        "chain_id": chain_id,
        "market_id": market_id.lower(),
        "fork_block": block,
        "engine": engine,
        "amount": str(amount),
        "scenarios": outcomes,
        "seconds": round(time.monotonic() - started, 2),
        "unrecorded_reads": upstream.unrecorded if isinstance(upstream, Fresh) else 0,
    }


def _one(
    fork: ForkEngine,
    chain_id: int,
    market_id: str,
    amount: int,
    scenario: Scenario,
    borrowers: Any,
) -> dict[str, Any]:
    runner = Runner(fork, chain_id, market_id)
    shares = _deposit(fork, runner, amount)
    result = runner.run(scenario, borrowers.borrowers, [AGENT])
    return _outcome(result, amount, shares)


def _outcome(result: dict[str, Any], amount: int, shares: int) -> dict[str, Any]:
    agent = next(v for v in result["vaults"] if v["vault"] == AGENT)
    after = result["after"]
    supply, borrow = int(after["supply_assets"]), int(after["borrow_assets"])
    liquidity = max(supply - borrow, 0)
    claim = int(agent["supplied_after"])
    exit_now = min(claim, liquidity)
    stuck = sum(int(p["debt"]) for p in result["left_unhealthy"])
    price = int(result["oracle_price_after"])
    sold_value = sum(
        int(item["seized_assets"]) * price // ORACLE_PRICE_SCALE for item in result["liquidations"]
    )
    proceeds = sum(int(item["sale_proceeds"]) for item in result["liquidations"])
    return {
        "scenario": result["scenario"]["name"],
        "scenario_sha256": result["scenario"]["sha256"],
        "deposit": str(amount),
        "supply_shares": str(shares),
        "claim_after": str(claim),
        "loss": agent["loss"],
        "loss_bps": agent["loss_bps_of_supplied"],
        "exit_now": str(exit_now),
        "exit_now_bps": bps(exit_now, amount),
        "liquidity_after": str(liquidity),
        "liquidity_after_bps_of_supply": bps(liquidity, supply),
        "stuck_debt": str(stuck),
        "stuck_debt_bps_of_supply": bps(stuck, supply),
        "positions_left_unhealthy": len(result["left_unhealthy"]),
        "liquidations": len(result["liquidations"]),
        "sale_slippage_bps": bps(sold_value - proceeds, sold_value) if sold_value else None,
        "bad_debt_total_bps_of_supply": result["totals"]["bad_debt_total_bps_of_supply"],
    }
