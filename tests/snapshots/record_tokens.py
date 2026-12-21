"""Record token control and backing documents for their checks' tests. A maintainer tool.

    RISKDESK_RPC_URL_1=... uv run python -m tests.snapshots.record_tokens

Each entry in TOKENS, BACKINGS and SUPPLIES is read once at the chain's latest block and written to
tests/snapshots/tokens/ with every RPC request and answer, so a test can rebuild the
document with no network. Re-record only on purpose: the documents change with the chain,
and the tests name what they hold.

ROLES entries are control documents read with the token's role events, at a pinned block
on an archive node (``RISKDESK_ARCHIVE_RPC_URL_<chain id>``, ``--roles-only``).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from pydantic import BaseModel

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.jsonrpc import JsonRpc, RecordingRpc, ReplayRpc
from riskdesk.adapters.token_backing import BackingReader
from riskdesk.adapters.token_control import ControlReader
from riskdesk.adapters.token_supply import read_token_supply
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import dumps

HERE = Path(__file__).resolve().parent / "tokens"

# (chain id, token, why it is here)
TOKENS: list[tuple[int, str, str]] = [
    (1, "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0", "wstETH: no proxy, no role found"),
    (
        1,
        "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf",
        "cbBTC: every role at an address with no code",
    ),
    (1, "0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98", "kBTC: ProxyAdmin owned by one address"),
    (1, "0x45804880de22913dafe09f4980848ece6ecbaf78", "PAXG: proxy admin and owner are a timelock"),
    (
        1,
        "0xbf4e3fbe8b60062a00c7a6b1d97d0d49c2971a19",
        "USPC: proxy with no admin; timelock role admin",
    ),
    (1, "0xce6170ea245dc8d1f275a710a062b70f125f0110", "FXRP: proxy admin is a 6-of-11 Safe"),
    (1, "0xec53bf9167f50cdeb3ae105f56099aaab9061f83", "EIGEN: proxy admin is a 1-of-2 Safe"),
    (1, "0xf7d85ec4e7710f71992752eac2111312e73e9c9c", "ftUSD: roles at a Safe with a module"),
    (1, "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599", "WBTC: owner is a contract not recognised"),
]


# (chain id, token, why it is here)
BACKINGS: list[tuple[int, str, str]] = [
    (1, "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0", "wstETH: a wrapper with a stated rate"),
    (1, "0xbf4e3fbe8b60062a00c7a6b1d97d0d49c2971a19", "USPC: a vault share"),
    (1, "0xd59836101ff3b1dfb1da95ba541a68ae3d5fd76e", "PT-USD3: PT, SY, vault share, USDC"),
    (1, "0xc1ea9419dd1dab4dd54aa13b13a766e4de22ebc3", "PT-fxSAVE: four layers below the token"),
    (1, "0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98", "kBTC: a LayerZero token, no layer below"),
    (1, "0x91d14789071e5e195ffc9f745348736677de3292", "dCOMP: a wrapper that states no rate"),
    (1, "0xbeef01735c132ada46aa9aa4c54623caa92a64cb", "steakUSDC: a MetaMorpho vault share"),
    (8453, "0x2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22", "cbETH on Base: OP Stack bridged"),
    (1, "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf", "cbBTC: nothing below it on chain"),
    (
        1,
        "0xbf29043164660c60a2a72cd15ffe2304e87b6838",
        "armUSDTp: a vault share, for its supply fixture",
    ),
]

# (chain id, token, why it is here): mints and burns over the 24 hours before the block
SUPPLIES: list[tuple[int, str, str]] = [
    (1, "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf", "cbBTC: an issuer mint"),
    (1, "0x73e0c0d45e048d25fc26fa3159b0aa04bfa4db98", "kBTC: a few mints and burns"),
    (1, "0xd59836101ff3b1dfb1da95ba541a68ae3d5fd76e", "PT-USD3: redemptions shrink the supply"),
    (1, "0xbf29043164660c60a2a72cd15ffe2304e87b6838", "armUSDTp: one large deposit"),
    (1, "0xdac17f958d2ee523a2206206994597c13d831ec7", "USDT: issues without a Transfer event"),
]


# (chain id, token, block, why it is here): control read with the role events
ROLES: list[tuple[int, str, int, str]] = [
    (
        1,
        "0x66a1e37c9b0eaddca17d3662d6c05f4decf3e110",
        24659163,
        "USR a week before its mint: a role with no getter, held by contracts",
    ),
    (
        1,
        "0xf7d85ec4e7710f71992752eac2111312e73e9c9c",
        26669171,
        "ftUSD: the role events add no key behind a minting contract",
    ),
]
ROLE_BLOCKS = {(c, t): b for c, t, b, _ in ROLES}


def path_for(chain_id: int, token: str) -> Path:
    return HERE / str(chain_id) / f"token-{token[:18]}"


def read(what: str, evm: EvmReader, token: str) -> BaseModel:
    """``what`` is ``control``, ``backing`` or ``supply``: the document's file suffix."""
    if what == "control":
        return ControlReader(evm).token(token)
    if what == "roles":
        return ControlReader(evm).token(token, role_events=True)
    if what == "backing":
        return BackingReader(evm).token(token)
    return read_token_supply(evm, token)


def recording(what: str, chain_id: int, token: str) -> Path:
    base = path_for(chain_id, token)
    return base.with_suffix(".rpc.json" if what == "control" else f".{what}.rpc.json")


def record(what: str, chain_id: int, token: str, block: int | None) -> int:
    name = f"RISKDESK_{'ARCHIVE_' if what == 'roles' else ''}RPC_URL_{chain_id}"
    url = os.environ.get(name)
    if not url:
        sys.exit(f"set {name}")
    # The archive plan limits requests per second: pace the long log read and wait it out.
    paced = {"min_interval": 0.4, "backoff": (5.0, 10.0, 20.0, 40.0, 60.0)}
    rpc = RecordingRpc(JsonRpc(url, timeout=60, **(paced if what == "roles" else {})))
    evm = open_chain(rpc, chain_id, block)
    document = read(what, evm, token)
    base = path_for(chain_id, token)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(f".{what}.json").write_text(dumps(document))
    rpc.save(recording(what, chain_id, token), chain_id=chain_id, block=evm.block, token=token)
    print(f"{base.name} {what}: block {evm.block}, {evm.requests} requests")
    return evm.block


def replay(what: str, chain_id: int, token: str) -> None:
    base = path_for(chain_id, token)
    meta = json.loads(recording(what, chain_id, token).read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    base.with_suffix(f".{what}.json").write_text(dumps(read(what, evm, token)))
    print(f"{base.name} {what}: replayed at block {meta['block']}")


if __name__ == "__main__":
    args = sys.argv[1:]
    only = next((a[2:-5] for a in args if a.endswith("-only")), None)
    lists = (("control", TOKENS), ("backing", BACKINGS), ("supply", SUPPLIES))
    todo = [(what, c, t) for what, entries in lists for c, t, _ in entries if only in (None, what)]
    todo += [("roles", c, t) for c, t, _, _ in ROLES if only in (None, "roles")]
    pinned: dict[tuple[str, int], int] = {}
    for what, chain_id, token in todo:
        if "--replay" in args:
            replay(what, chain_id, token)
        else:
            key = (what, chain_id)
            block = ROLE_BLOCKS[chain_id, token] if what == "roles" else pinned.get(key)
            pinned[key] = record(what, chain_id, token, block)
