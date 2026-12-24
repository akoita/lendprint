"""Stress one market: read who borrowed, then run each scenario from the fork block.

On ``revm`` the scenarios can be shared out over several engines, one per worker
process: each engine starts every scenario from the same snapshot of the block, so the
results do not depend on how many workers ran them or in what order.
"""

from __future__ import annotations

import multiprocessing
import os
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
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


def _run_share(
    relay_url: str,
    block: int,
    chain_id: int,
    sim: str | None,
    market_id: str,
    borrowers: list[str],
    vaults: list[str],
    scenarios: list[Scenario],
) -> list[dict[str, Any]]:
    """One engine for a share of the scenarios: each starts from the same snapshot of the
    fork block, so state read for one scenario is not read again."""
    results = []
    with RevmFork(relay_url, block, chain_id, sim) as warm:
        for scenario in scenarios:
            base = warm.snapshot()
            results.append(Runner(warm, chain_id, market_id).run(scenario, borrowers, vaults))
            warm.revert(base)
    return results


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
    workers: int = 1,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The result of each scenario, and what the run cost.

    ``upstream`` is an archive node or a recording of one. Only reads go to it: the forks
    reach it through a relay that refuses every other method. ``engine`` is ``anvil``
    (the reference) or ``revm`` (the in-process engine, ``lendprint-sim``). ``workers``
    is how many ``revm`` engines run at once; 0 means one per core. Anvil runs one.
    """
    if engine not in ("anvil", "revm"):
        raise ValueError(f"unknown engine {engine}: anvil or revm")
    if chain_id not in MORPHO_BLUE:
        raise ValueError(f"the stress runner does not know chain {chain_id}")
    if workers < 0 or (engine == "anvil" and workers > 1):
        raise ValueError("workers: 0 or more, and only the revm engine runs more than one")
    workers = workers or os.cpu_count() or 1
    workers = max(1, min(workers, len(scenarios)))
    started = time.monotonic()
    evm = EvmReader(upstream, chain_id, block)
    borrowers = read_borrowers(evm, MORPHO_BLUE[chain_id], market_id, step=log_step)
    results = []
    with Relay(upstream) as relay:
        if engine == "revm":
            shares = [list(scenarios[i::workers]) for i in range(workers)]
            job = (relay.url, block, chain_id, sim, market_id, borrowers.borrowers, list(vaults))
            if workers == 1:
                parts = [_run_share(*job, shares[0])]
            else:
                # Fresh interpreters (spawn): a worker shares nothing with this process
                # but the relay's address.
                context = multiprocessing.get_context("spawn")
                with ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
                    parts = list(pool.map(_run_share, *zip(*[(*job, s) for s in shares])))
            # Back into the order the scenarios were given in.
            for index in range(len(scenarios)):
                result = parts[index % workers][index // workers]
                result["before"]["borrowers_ever"] = borrowers.ever
                results.append(result)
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
        "workers": workers if engine == "revm" else 1,
    }
    return results, cost
