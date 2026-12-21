"""Record Morpho snapshots for the replay tests. A maintainer tool, not a test.

    RISKDESK_RPC_URL_1=... RISKDESK_RPC_URL_8453=... uv run python -m tests.snapshots.record

Each entry in SNAPSHOTS is read once at the chain's latest block. The recording (every
RPC request and answer) and the reader's output are written to tests/snapshots/morpho/.
Re-record only on purpose: the expected files change with the chain.

    uv run python -m tests.snapshots.record --replay

rewrites every expected file from its existing recording, with no network. Use it after a
schema change that adds no read, then check that the diff holds only that change. A reader
change that adds a read fails here on the first request the recording lacks: re-record it.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from riskdesk.adapters.jsonrpc import JsonRpc, RecordingRpc, ReplayRpc
from riskdesk.app.services import morpho_at
from riskdesk.schema.market_config import dumps

HERE = Path(__file__).resolve().parent / "morpho"

# (chain id, "market" | "vault", target, why it is here)
SNAPSHOTS: list[tuple[int, str, str, str]] = [
    (
        1,
        "market",
        "0x64d65c9a2d91c36d56fbc42d69e979335320169b3df63bf92789e2c8883fcc64",
        "USDC/cbBTC: one Chainlink proxy feed; ZeppelinOS-proxy collateral",
    ),
    (
        1,
        "market",
        "0x3a85e619751152991742810df6ec69ce473daef99e28a64ab2340d7b7ccfee49",
        "USDC/WBTC: V1 oracle with three Chainlink feeds",
    ),
    (
        1,
        "market",
        "0xe7e9694b754c4d4f7e21faf7223f6fa71abaeb10296a4c43a54a7977149687d2",
        "USDT/wstETH: V1 oracle; USDT's isBlackListed getter",
    ),
    (
        1,
        "market",
        "0x37a584c981f6f59f7532ae5565732ee54647773d425978eb94d4cd29c21ff53b",
        "USDT/PT-USD3 (December 2026): composite oracle, three feeds of two kinds; matured PT",
    ),
    (
        1,
        "market",
        "0x2155de91b2bad8b8173657cfd6caea9015c8b78feec16acd97982b9ecc4cb153",
        "USDC/USPC: composite oracle, two feeds and an ERC-4626 vault",
    ),
    (
        1,
        "market",
        "0x8e6aeb10c401de3279ac79b4b2ea15fc94b7d9cfc098d6c2a1ff7b2b26d9d02c",
        "DAI/USDe: fixed price oracle, no feeds and no vaults",
    ),
    (
        1,
        "market",
        "0xb8fc70e82bc5bb53e773626fcc6a23f7eefa036918d7ef216ecfb1950a94a85e",
        "WETH/wstETH: an AggregatorV3 feed that is not a Chainlink proxy",
    ),
    (
        1,
        "market",
        "0x3db97ef6275e32389d0b6fb5d342e8c1d04b6bd867d99cb8bdcef177a8dc5b3b",
        "USDC/PT-reUSD: Pendle PT collateral priced by one wrapper feed over a Pendle oracle",
    ),
    (
        1,
        "market",
        "0x31574e41d775153b4eff2f32f6c00a0bc021d62b61132935a21ccc561cd7d882",
        "USDT/PT-USD3 (July 2027): a Pendle oracle read directly, before maturity",
    ),
    (
        1,
        "market",
        "0x15bb2a6af0c909eed19fb1f2ceeead34ecbdcba626de752c6b09389ee14eec32",
        "RLUSD/kBTC: EIP-1967-proxy tokens on both sides",
    ),
    (
        1,
        "market",
        "0xe2ef7a07bb2d2b16f5c6a47aa41afe13f44951376cc53ff2c51f31ddf84f6974",
        "msUSD idle market: no collateral, no oracle, no IRM",
    ),
    (
        1,
        "market",
        "0x4fe72543c5c95cd6b5f3cb516cd235ba882e2e705fe3424db6f99dfe5811d0d3",
        "USDT/cbBTC: a custom oracle the reader does not know, reported as unknown",
    ),
    (
        1,
        "market",
        "0x8eaf7b29f02ba8d8c1d7aeb587403dcb16e2e943e4e2f5f94b0963c2386406c9",
        "USDC/PAXG: Pyth-backed AggregatorV3 ports, 100% utilisation",
    ),
    (
        8453,
        "market",
        "0x9103c3b4e834476c9a62ea009ba2c884ee42e94e6e314a26f04d312434191836",
        "Base USDC/cbBTC",
    ),
    (
        8453,
        "market",
        "0x8793cf302b8ffd655ab97bd1c695dbd967807e8367a65cb2f4edaf1380ba1bda",
        "Base USDC/WETH",
    ),
    (1, "vault", "0xbeef01735c132ada46aa9aa4c54623caa92a64cb", "Steakhouse USDC MetaMorpho vault"),
    (
        8453,
        "vault",
        "0xbeef010f9cb27031ad51e3333f9af9c6b1228183",
        "Base Steakhouse USDC MetaMorpho vault",
    ),
    (
        1,
        "vault",
        "0xbeeff2c5bf38f90e3482a8b19f12e5a6d2fca757",
        "Steakhouse High Yield USDC Vault V2: a market adapter and an adapter of unknown type",
    ),
    (
        8453,
        "vault",
        "0x8effa741061aaa2d8a5012a9b09a2d31d8b628d7",
        "Base ARCHITECT Global Value Vault V2: one Morpho Vault V1 adapter",
    ),
    (
        1,
        "vault",
        "0x6dc58a0fdfc8d694e571dc59b9a52eeea780e6bf",
        "Sentora RLUSD Main Vault V2: the only lender in the recorded kBTC/RLUSD market",
    ),
]


def path_for(chain_id: int, kind: str, target: str) -> Path:
    return HERE / str(chain_id) / f"{kind}-{target[:18]}"


def record(chain_id: int, kind: str, target: str) -> None:
    url = os.environ.get(f"RISKDESK_RPC_URL_{chain_id}")
    if not url:
        sys.exit(f"set RISKDESK_RPC_URL_{chain_id}")
    rpc = RecordingRpc(JsonRpc(url, timeout=30))
    reader = morpho_at(rpc, chain_id)
    document = reader.market(target) if kind == "market" else reader.vault(target)
    base = path_for(chain_id, kind, target)
    rpc.save(
        base.with_suffix(".rpc.json"),
        chain_id=chain_id,
        block=reader.evm.block,
        kind=kind,
        target=target,
    )
    base.with_suffix(".expected.json").write_text(dumps(document))
    print(f"{base.name}: block {reader.evm.block}, {reader.evm.requests} requests")


def replay(chain_id: int, kind: str, target: str) -> None:
    base = path_for(chain_id, kind, target)
    meta = json.loads(base.with_suffix(".rpc.json").read_text())
    reader = morpho_at(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    document = reader.market(target) if kind == "market" else reader.vault(target)
    base.with_suffix(".expected.json").write_text(dumps(document))
    print(f"{base.name}: replayed at block {meta['block']}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--replay"]:
        for chain_id, kind, target, _why in SNAPSHOTS:
            replay(chain_id, kind, target)
        sys.exit(0)
    # Optional arguments: record only the targets that start with one of them.
    only = tuple(arg.lower() for arg in sys.argv[1:])
    for chain_id, kind, target, _why in SNAPSHOTS:
        if not only or target.startswith(only):
            record(chain_id, kind, target)
