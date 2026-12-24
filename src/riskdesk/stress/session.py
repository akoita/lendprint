"""Stress one market: read who borrowed, then run each scenario on its own fresh fork."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from riskdesk.adapters.evm import EvmReader, Rpc
from riskdesk.adapters.jsonrpc import RpcError
from riskdesk.adapters.morpho import MORPHO_BLUE
from riskdesk.stress.fork import Fork
from riskdesk.stress.positions import read_borrowers
from riskdesk.stress.relay import Relay
from riskdesk.stress.revm_fork import RevmFork
from riskdesk.stress.runner import Runner
from riskdesk.stress.scenario import Scenario


def stress_market(
    upstream: Rpc,
    chain_id: int,
    block: int,
    market_id: str,
    scenarios: Sequence[Scenario],
    vaults: Sequence[str] = (),
    anvil: str | None = None,
    log_step: int = 10_000,
    engine: str = "anvil",
    sim: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The result of each scenario, and what the run cost.

    ``upstream`` is an archive node or a recording of one. Only reads go to it: the forks
    reach it through a relay that refuses every other method. ``engine`` is ``anvil``
    (the reference) or ``revm`` (the in-process engine, ``lendprint-sim``).
    """
    if engine not in ("anvil", "revm"):
        raise ValueError(f"unknown engine {engine}: anvil or revm")
    if chain_id not in MORPHO_BLUE:
        raise ValueError(f"the stress runner does not know chain {chain_id}")
    started = time.monotonic()
    evm = EvmReader(upstream, chain_id, block)
    borrowers = read_borrowers(evm, MORPHO_BLUE[chain_id], market_id, step=log_step)
    results = []
    with Relay(upstream) as relay:
        if engine == "revm":
            # One engine for every scenario: each starts from the same snapshot of the
            # fork block, so state read for one scenario is not read again.
            with RevmFork(relay.url, block, chain_id, sim) as warm:
                for scenario in scenarios:
                    base = warm.snapshot()
                    runner = Runner(warm, chain_id, market_id)
                    result = runner.run(scenario, borrowers.borrowers, list(vaults))
                    result["before"]["borrowers_ever"] = borrowers.ever
                    results.append(result)
                    warm.revert(base)
        else:
            for scenario in scenarios:
                with Fork(relay.url, block, anvil) as fork:
                    runner = Runner(fork, chain_id, market_id)
                    result = runner.run(scenario, borrowers.borrowers, list(vaults))
                    result["before"]["borrowers_ever"] = borrowers.ever
                    results.append(result)
                lost = relay.lost()
                if lost:
                    raise RpcError(f"the fork got no answer for some requests: {lost}")
        lost = relay.lost()
        if lost:
            raise RpcError(f"the fork got no answer for some requests: {lost}")
        forwarded = relay.forwarded
    cost = {
        "seconds": round(time.monotonic() - started, 1),
        "requests_for_borrowers": evm.requests,
        "requests_from_forks": forwarded,
        "borrowers_from_block": borrowers.from_block,
        "engine": engine,
    }
    return results, cost
