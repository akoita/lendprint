"""Use cases: the domain driven through its ports."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from riskdesk.adapters.evm import EvmReader, Rpc
from riskdesk.adapters.jsonrpc import RpcError
from riskdesk.adapters.morpho import MorphoReader
from riskdesk.domain.feeds import check_reading
from riskdesk.domain.models import Finding, PriceReading
from riskdesk.domain.ports import Clock, FindingStore, Notifier, PriceFeed


def check_feed(
    feed_address: str,
    feeds: PriceFeed,
    store: FindingStore,
    notifiers: Sequence[Notifier],
    clock: Clock,
    max_age: timedelta,
) -> tuple[PriceReading, list[Finding]]:
    """Read one feed, record and send any findings, and return both."""
    reading = feeds.latest(feed_address)
    findings = check_reading(reading, clock.now(), max_age)
    for finding in findings:
        store.add(finding)
    for notifier in notifiers:
        notifier.send(findings)
    return reading, findings


def open_chain(rpc: Rpc, chain_id: int, block: int | None = None) -> EvmReader:
    """A reader pinned to ``block`` (or the latest block) on a node that must be ``chain_id``."""
    requests = 1
    actual = int(str(rpc.call("eth_chainId", [])), 16)
    if actual != chain_id:
        raise RpcError(f"the RPC endpoint serves chain {actual}, not {chain_id}")
    if block is None:
        requests += 1
        block = int(str(rpc.call("eth_blockNumber", [])), 16)
    reader = EvmReader(rpc, chain_id, block)
    reader.requests = requests
    return reader


def morpho_at(rpc: Rpc, chain_id: int, block: int | None = None) -> MorphoReader:
    return MorphoReader(open_chain(rpc, chain_id, block))
