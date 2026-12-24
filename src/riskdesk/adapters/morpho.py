"""Read a Morpho Blue market, or a MetaMorpho vault, into the market configuration schema.

Reads only: ``eth_call``, ``eth_getStorageAt`` and ``eth_getCode`` at one pinned block.
Each field cites the read it came from. Anything the reader cannot establish is
``unknown`` with the raw evidence; the reader never fills a gap with a default.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import TypeVar, cast

from riskdesk.adapters.evm import EvmReader, Read
from riskdesk.schema.market_config import (
    Allocation,
    Evidence,
    Feed,
    InterestRateModel,
    LatestRound,
    Market,
    MarketState,
    Observed,
    Oracle,
    PendlePool,
    Proxy,
    Token,
    UpdateGaps,
    Vault,
    VaultLeg,
    VaultV2,
)

T = TypeVar("T")

# Morpho Blue is deployed at the same address on Ethereum and Base.
MORPHO_BLUE = {
    1: "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb",
    8453: "0xbbbbbbbbbb9cc5e90e3b3af64bdaf62c37eeffcb",
}
ZERO = "0x" + "00" * 20
WAD = 10**18
# Morpho Blue's virtual shares and assets (SharesMathLib).
VIRTUAL_SHARES = 10**6
VIRTUAL_ASSETS = 1

# Proxy storage slots: (pattern, implementation slot, admin slot).
# EIP-1967 is keccak256("eip1967.proxy.implementation") - 1 (and admin); ZeppelinOS, used by
# USDC's FiatTokenProxy, is keccak256("org.zeppelinos.proxy.implementation") (and admin).
PROXY_SLOTS = (
    (
        "eip1967",
        "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc",
        "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103",
    ),
    (
        "zeppelinos",
        "0x7050c9e0f4ca769c69bd3a8ef740bc37934f8e2c036e5a723fd8ee048ed3f8c3",
        "0x10d6a54a4754c8869d6886b5f5d7fbfa5b4522237ea5c60d11bc4e7a1ff9390b",
    ),
)

# Blacklist getters in the wild, checked in this order: Circle (USDC), Tether (USDT).
BLACKLIST_GETTERS = ("isBlacklisted(address)", "isBlackListed(address)")

# How many rounds before the latest are read to measure update gaps: one request each.
PAST_ROUNDS = 4
ROUND_MASK = (1 << 64) - 1
FIRST_SLOT = "0x" + "00" * 32
NOT_ON_CHAIN = "Chainlink keeps heartbeat and deviation off chain; no contract read returns them"


def evidence(read: Read) -> Evidence:
    if read.call == "eth_getCode":
        kind = "code"
    elif read.call.startswith("storage["):
        kind = "storage"
    else:
        kind = "eth_call"
    return Evidence(
        kind=kind,  # type: ignore[arg-type]
        address=read.address,
        call=read.call,
        args=list(read.args),
        raw=read.raw,
        error=read.error,
    )


def observed[T](read: Read, value: Callable[[tuple[object, ...]], T] | None = None) -> Observed[T]:
    """``ok`` with the decoded value, or ``unknown`` with the reason the read gave."""
    if not read.ok:
        return Observed(status="unknown", reason=read.error, evidence=[evidence(read)])
    assert read.values is not None
    picked = value(read.values) if value else cast(T, read.values[0])
    return Observed(status="ok", value=picked, evidence=[evidence(read)])


def unknown(reason: str, *reads: Read) -> Observed:
    return Observed(status="unknown", reason=reason, evidence=[evidence(r) for r in reads])


def derived[T](value: T, call: str, *sources: Observed) -> Observed[T]:
    cites = [Evidence(kind="derived", call=call)]
    for source in sources:
        cites.extend(source.evidence)
    return Observed(status="ok", value=value, evidence=cites)


def _first(values: tuple[object, ...]) -> object:
    return values[0]


def _str(values: tuple[object, ...]) -> str:
    return str(values[0])


def _slot_address(values: tuple[object, ...]) -> str:
    word = bytes.fromhex(str(values[0])[2:])
    return "0x" + word[12:].hex()


class MorphoReader:
    """One chain at one block. Create one per snapshot."""

    def __init__(self, evm: EvmReader):
        if evm.chain_id not in MORPHO_BLUE:
            raise ValueError(f"no Morpho Blue deployment known for chain {evm.chain_id}")
        self.evm = evm
        self.morpho = MORPHO_BLUE[evm.chain_id]

    # ---------------------------------------------------------------- markets

    def market(self, market_id: str) -> Market:
        market_id = market_id.lower()
        params = self.evm.call(
            self.morpho,
            "idToMarketParams(bytes32)",
            ["address", "address", "address", "address", "uint256"],
            [market_id],
        )
        if not params.ok:
            raise LookupError(f"market {market_id}: {params.error}")
        assert params.values is not None
        loan, collateral, oracle, irm, lltv = params.values
        if loan == ZERO and lltv == 0:
            raise LookupError(f"market {market_id} does not exist on chain {self.evm.chain_id}")
        return Market(
            chain_id=self.evm.chain_id,
            block=self.evm.block,
            morpho=self.morpho,
            market_id=market_id,
            loan_token=self.token(str(loan)),
            collateral_token=self.token(str(collateral)),
            oracle=self.oracle(str(oracle)),
            irm=self.irm(str(irm), market_id),
            lltv=observed(params, lambda v: str(v[4])),
            state=self.market_state(market_id),
        )

    def market_state(self, market_id: str) -> MarketState:
        read = self.evm.call(
            self.morpho,
            "market(bytes32)",
            ["uint128", "uint128", "uint128", "uint128", "uint128", "uint128"],
            [market_id],
        )
        supply = observed(read, lambda v: str(v[0]))
        borrow = observed(read, lambda v: str(v[2]))
        if read.ok and supply.value is not None and borrow.value is not None:
            s, b = int(supply.value), int(borrow.value)
            utilization = (
                derived(str(b * WAD // s), "totalBorrowAssets * 1e18 / totalSupplyAssets", supply)
                if s
                else derived("0", "no supply: utilization is zero", supply)
            )
            liquidity = derived(str(s - b), "totalSupplyAssets - totalBorrowAssets", supply)
        else:
            utilization = unknown("market() did not answer", read)
            liquidity = unknown("market() did not answer", read)
        return MarketState(
            total_supply_assets=supply,
            total_supply_shares=observed(read, lambda v: str(v[1])),
            total_borrow_assets=borrow,
            total_borrow_shares=observed(read, lambda v: str(v[3])),
            last_update=observed(read, lambda v: int(str(v[4]))),
            fee=observed(read, lambda v: str(v[5])),
            utilization_wad=utilization,
            available_liquidity=liquidity,
        )

    # ---------------------------------------------------------------- tokens

    def token(self, address: str) -> Token:
        if address == ZERO:
            nothing = unknown("zero address: no token")
            return Token(
                address=address,
                symbol=nothing,
                name=nothing,
                decimals=nothing,
                code_hash=nothing,
                proxy=Proxy(kind="not_detected", implementation=nothing, admin=nothing),
                owner=nothing,
                pausable=nothing,
                paused=nothing,
                blacklist=nothing,
            )
        paused = self.evm.call(address, "paused()", ["bool"])
        return Token(
            address=address,
            symbol=self._text(address, "symbol()"),
            name=self._text(address, "name()"),
            decimals=observed(
                self.evm.call(address, "decimals()", ["uint8"]), lambda v: int(str(v[0]))
            ),
            code_hash=observed(self.evm.code_hash(address)),
            proxy=self.proxy(address),
            owner=observed(self.evm.call(address, "owner()", ["address"])),
            pausable=(
                derived(paused.ok, "paused() answers a bool", observed(paused))
                if paused.ok
                else unknown("paused() did not answer a bool: no standard pause flag found", paused)
            ),
            paused=observed(paused),
            blacklist=self._blacklist(address),
        )

    def _text(self, address: str, signature: str) -> Observed[str]:
        """ERC-20 ``string`` metadata, or the older ``bytes32`` form (MKR, SAI)."""
        read = self.evm.call(address, signature, ["string"])
        if read.ok:
            return observed(read, _str)
        fixed = self.evm.call(address, signature, ["bytes32"])
        if fixed.ok:
            raw = bytes.fromhex(str(fixed.values[0])[2:]).rstrip(b"\0") if fixed.values else b""
            try:
                return Observed(
                    status="ok",
                    value=raw.decode("utf-8"),
                    evidence=[evidence(read), evidence(fixed)],
                )
            except UnicodeDecodeError:
                pass
        return unknown(f"{signature} answered neither a string nor a bytes32 text", read)

    def _blacklist(self, address: str) -> Observed[bool]:
        reads = []
        for getter in BLACKLIST_GETTERS:
            read = self.evm.call(address, getter, ["bool"], [ZERO])
            reads.append(read)
            if read.ok:
                return Observed(
                    status="ok",
                    value=True,
                    reason=f"{getter} answers",
                    evidence=[evidence(r) for r in reads],
                )
        return Observed(
            status="unknown",
            reason="no known blacklist getter answered; the token may still restrict transfers",
            evidence=[evidence(r) for r in reads],
        )

    def proxy(self, address: str) -> Proxy:
        reads: list[Read] = []
        for pattern, impl_slot, admin_slot in PROXY_SLOTS:
            impl = self.evm.storage(address, impl_slot)
            admin = self.evm.storage(address, admin_slot)
            reads += [impl, admin]
            implementation = observed(impl, _slot_address)
            if implementation.value not in (None, ZERO):
                return Proxy(
                    kind=pattern,  # type: ignore[arg-type]
                    implementation=implementation,
                    admin=observed(admin, _slot_address),
                )
        none_found = unknown(
            "no EIP-1967 or ZeppelinOS implementation slot is set; other proxy patterns "
            "(beacons, diamonds, custom slots) are not checked",
            *reads,
        )
        return Proxy(kind="not_detected", implementation=none_found, admin=none_found)

    # ---------------------------------------------------------------- oracle

    def oracle(self, address: str) -> Oracle:
        """MorphoChainlinkOracleV2 (two vaults), V1 (one ``VAULT``), or ``unknown``."""
        code_hash: Observed[str] = observed(self.evm.code_hash(address))
        price = self.evm.call(address, "price()", ["uint256"])
        scale = self.evm.call(address, "SCALE_FACTOR()", ["uint256"])
        roles = ("base_feed_1", "base_feed_2", "quote_feed_1", "quote_feed_2")
        feed_reads = {
            role: self.evm.call(address, f"{role.upper()}()", ["address"]) for role in roles
        }
        tried: list[Read] = [scale, *feed_reads.values()]
        vault_reads: dict[str, tuple[Read, Read]] = {
            role: (
                self.evm.call(address, f"{role.upper()}()", ["address"]),
                self.evm.call(address, f"{role.upper()}_CONVERSION_SAMPLE()", ["uint256"]),
            )
            for role in ("base_vault", "quote_vault")
        }
        kind = "morpho_chainlink_v2"
        tried += [r for pair in vault_reads.values() for r in pair]
        if not all(r.ok for pair in vault_reads.values() for r in pair):
            # V1 has a single vault on the base side.
            v1 = (
                self.evm.call(address, "VAULT()", ["address"]),
                self.evm.call(address, "VAULT_CONVERSION_SAMPLE()", ["uint256"]),
            )
            tried += list(v1)
            vault_reads = {"base_vault": v1}
            kind = "morpho_chainlink_v1"
        used = [scale, *feed_reads.values(), *(r for pair in vault_reads.values() for r in pair)]
        if not all(r.ok for r in used):
            return Oracle(
                address=address,
                kind="unknown",
                code_hash=code_hash,
                price=observed(price, _str),
                scale_factor=observed(scale, _str),
                fixed_price=unknown(
                    "not a MorphoChainlinkOracle V1 or V2: its feed and vault getters did not all answer",
                    *tried,
                ),
                feeds=[],
                vaults=[],
            )
        feeds = [
            self.feed(role, str(read.values[0]))
            for role, read in feed_reads.items()
            if read.values and read.values[0] != ZERO
        ]
        vaults = [
            self.vault_leg(role, str(vault.values[0]), int(str(sample.values[0])))  # type: ignore[index]
            for role, (vault, sample) in vault_reads.items()
            if vault.values and vault.values[0] != ZERO
        ]
        fixed = not feeds and not vaults
        return Oracle(
            address=address,
            kind=kind,  # type: ignore[arg-type]
            code_hash=code_hash,
            price=observed(price, _str),
            scale_factor=observed(scale, _str),
            fixed_price=Observed(
                status="ok",
                value=fixed,
                reason=(
                    "every feed and vault is the zero address: price() is SCALE_FACTOR"
                    if fixed
                    else None
                ),
                evidence=[evidence(r) for r in used],
            ),
            feeds=feeds,
            vaults=vaults,
        )

    def feed(self, role: str, address: str) -> Feed:
        description = self.evm.call(address, "description()", ["string"])
        decimals = self.evm.call(address, "decimals()", ["uint8"])
        latest = self.evm.call(
            address, "latestRoundData()", ["uint80", "int256", "uint256", "uint256", "uint80"]
        )
        aggregator = self.evm.call(address, "aggregator()", ["address"])
        if aggregator.ok:
            kind = "chainlink_proxy"
        elif latest.ok and decimals.ok:
            kind = "aggregator_v3"
        else:
            kind = "unknown"
        not_on_chain: Observed[int] = Observed(status="unknown", reason=NOT_ON_CHAIN)
        return Feed(
            role=role,  # type: ignore[arg-type]
            address=address,
            kind=kind,  # type: ignore[arg-type]
            description=observed(description, _str),
            decimals=observed(decimals, lambda v: int(str(v[0]))),
            latest_round=observed(
                latest,
                lambda v: LatestRound(
                    round_id=str(v[0]),
                    answer=str(v[1]),
                    started_at=int(str(v[2])),
                    updated_at=int(str(v[3])),
                    answered_in_round=str(v[4]),
                ),
            ),
            aggregator=(
                observed(aggregator)
                if aggregator.ok
                else unknown(
                    "aggregator() did not answer: not a Chainlink proxy, the underlying source is not readable this way",
                    aggregator,
                )
            ),
            heartbeat_seconds=not_on_chain,
            deviation_bps=not_on_chain,
            update_gaps=self._update_gaps(address, latest),
            pool=self._pool(address, description),
        )

    def _update_gaps(self, address: str, latest: Read) -> Observed[UpdateGaps]:
        """Time between the feed's last ``PAST_ROUNDS + 1`` updates, from ``getRoundData``."""
        if not latest.values:
            return unknown("latestRoundData() did not answer", latest)
        round_id, updated_at = int(str(latest.values[0])), int(str(latest.values[3]))
        reads, times = [latest], [updated_at]
        for back in range(1, PAST_ROUNDS + 1):
            # The low 64 bits count rounds within a Chainlink phase; round 0 does not exist.
            if (round_id & ROUND_MASK) - back < 1:
                break
            read = self.evm.call(
                address,
                "getRoundData(uint80)",
                ["uint80", "int256", "uint256", "uint256", "uint80"],
                [round_id - back],
            )
            reads.append(read)
            if not read.values or int(str(read.values[3])) == 0:
                break
            times.append(int(str(read.values[3])))
        gaps = [newer - older for newer, older in itertools.pairwise(times)]
        if not gaps:
            return unknown(
                "no earlier round is readable, so update gaps cannot be measured", *reads
            )
        if any(gap <= 0 for gap in gaps):
            return unknown(
                "earlier round ids do not carry earlier timestamps: getRoundData serves no "
                "history here",
                *reads,
            )
        return derived(
            UpdateGaps(gaps_seconds=gaps, max_seconds=max(gaps)),
            "differences of updatedAt between consecutive rounds, newest first",
            *(observed(read) for read in reads),
        )

    def _pool(self, address: str, description: Read) -> Observed[PendlePool]:
        """The Pendle market behind a PT oracle: its tokens, maturity and reserves.

        Only a feed whose description names Pendle is asked. A wrapper feed (an Ojo PT feed
        clone) does not answer ``market()`` itself: it keeps the Pendle oracle in slot 0.
        """
        if not description.values or "pendle" not in str(description.values[0]).lower():
            return unknown("description() does not name a Pendle oracle: no pool looked for")
        source = address
        named = self.evm.call(source, "market()", ["address"])
        reads = [description, named]
        if not named.ok:
            slot = self.evm.storage(address, FIRST_SLOT)
            reads.append(slot)
            word = bytes.fromhex(str(slot.values[0])[2:]) if slot.values else b""
            if len(word) != 32 or any(word[:12]) or not any(word[12:]):
                return unknown(
                    "market() did not answer and storage slot 0 holds no address: the pool "
                    "behind this feed is not readable",
                    *reads,
                )
            source = "0x" + word[12:].hex()
            named = self.evm.call(source, "market()", ["address"])
            reads.append(named)
            if not named.ok:
                return unknown(
                    "neither the feed nor the address in its storage slot 0 answers market()",
                    *reads,
                )
        assert named.values is not None
        market = str(named.values[0])
        twap = self.evm.call(source, "twapDuration()", ["uint32"])
        tokens = self.evm.call(market, "readTokens()", ["address", "address", "address"])
        expiry = self.evm.call(market, "expiry()", ["uint256"])
        expired = self.evm.call(market, "isExpired()", ["bool"])
        state = self.evm.call(
            market, "_storage()", ["int128", "int128", "uint96", "uint16", "uint16", "uint16"]
        )
        reads += [twap, tokens, expiry, expired, state]
        for read in (twap, tokens, expiry, expired, state):
            if not read.values:
                return unknown(f"the Pendle market did not answer {read.call}", *reads)
        assert twap.values and tokens.values and expiry.values and expired.values
        assert state.values
        return derived(
            PendlePool(
                oracle=source,
                market=market,
                twap_seconds=int(str(twap.values[0])),
                sy=str(tokens.values[0]),
                pt=str(tokens.values[1]),
                expiry=int(str(expiry.values[0])),
                expired=bool(expired.values[0]),
                pt_reserve=str(state.values[0]),
                sy_reserve=str(state.values[1]),
            ),
            "the Pendle oracle's market(), and that market's tokens, expiry and _storage()",
            *(observed(read) for read in reads),
        )

    def vault_leg(self, role: str, address: str, sample: int) -> VaultLeg:
        asset_read = self.evm.call(address, "asset()", ["address"])
        asset: Observed[str] = observed(asset_read)
        if asset.value is not None:
            symbol = self._text(asset.value, "symbol()")
            decimals: Observed[int] = observed(
                self.evm.call(asset.value, "decimals()", ["uint8"]), lambda v: int(str(v[0]))
            )
        else:
            symbol = unknown("asset() did not answer, so there is no token to read", asset_read)
            decimals = unknown("asset() did not answer, so there is no token to read", asset_read)
        return VaultLeg(
            role=role,  # type: ignore[arg-type]
            address=address,
            conversion_sample=str(sample),
            asset=asset,
            asset_symbol=symbol,
            asset_decimals=decimals,
            convert_to_assets=observed(
                self.evm.call(address, "convertToAssets(uint256)", ["uint256"], [sample]), _str
            ),
        )

    # ---------------------------------------------------------------- IRM

    def irm(self, address: str, market_id: str) -> InterestRateModel:
        code_hash: Observed[str] = observed(self.evm.code_hash(address))
        if address == ZERO:
            return InterestRateModel(
                address=address,
                kind="unknown",
                code_hash=code_hash,
                rate_at_target=unknown("zero address: the market charges no interest"),
            )
        rate = self.evm.call(address, "rateAtTarget(bytes32)", ["int256"], [market_id])
        morpho = self.evm.call(address, "MORPHO()", ["address"])
        adaptive = rate.ok and morpho.ok and morpho.values == (self.morpho,)
        return InterestRateModel(
            address=address,
            kind="adaptive_curve" if adaptive else "unknown",
            code_hash=code_hash,
            rate_at_target=(
                observed(rate, _str)
                if adaptive
                else unknown(
                    "not an AdaptiveCurveIrm bound to this Morpho: rateAtTarget or MORPHO did not match",
                    rate,
                    morpho,
                )
            ),
        )

    # ---------------------------------------------------------------- vaults

    def vault(self, address: str) -> Vault | VaultV2:
        """A MetaMorpho vault, a Vault V2, or ``kind="unknown"`` with what answered."""
        address = address.lower()
        morpho = self.evm.call(address, "MORPHO()", ["address"])
        supply_len = self.evm.call(address, "supplyQueueLength()", ["uint256"])
        withdraw_len = self.evm.call(address, "withdrawQueueLength()", ["uint256"])
        is_metamorpho = (
            morpho.ok and morpho.values == (self.morpho,) and supply_len.ok and withdraw_len.ok
        )
        if not is_metamorpho:
            adapters_len = self.evm.call(address, "adaptersLength()", ["uint256"])
            if adapters_len.ok:
                from riskdesk.adapters.morpho_vault_v2 import read_vault_v2

                return read_vault_v2(self, address, adapters_len)

        def queue(name: str, length: Read) -> tuple[Observed[list[str]], list[str]]:
            if not length.ok or not length.values:
                return unknown(f"{name}Length() did not answer", length), []
            reads = [
                self.evm.call(address, f"{name}(uint256)", ["bytes32"], [i])
                for i in range(int(str(length.values[0])))
            ]
            if not all(r.ok for r in reads):
                return unknown(f"a {name} entry did not answer", length, *reads), []
            ids = [str(r.values[0]) for r in reads if r.values]
            return (
                Observed(
                    status="ok", value=ids, evidence=[evidence(length), *map(evidence, reads)]
                ),
                ids,
            )

        supply_queue, _supply_ids = queue("supplyQueue", supply_len)
        withdraw_queue, withdraw_ids = queue("withdrawQueue", withdraw_len)
        allocations = (
            [self.allocation(address, mid) for mid in withdraw_ids] if is_metamorpho else []
        )
        return Vault(
            chain_id=self.evm.chain_id,
            block=self.evm.block,
            kind="metamorpho" if is_metamorpho else "unknown",
            address=address,
            morpho=self.morpho,
            asset=observed(self.evm.call(address, "asset()", ["address"])),
            name=self._text(address, "name()"),
            symbol=self._text(address, "symbol()"),
            owner=observed(self.evm.call(address, "owner()", ["address"])),
            curator=observed(self.evm.call(address, "curator()", ["address"])),
            guardian=observed(self.evm.call(address, "guardian()", ["address"])),
            timelock_seconds=observed(
                self.evm.call(address, "timelock()", ["uint256"]), lambda v: int(str(v[0]))
            ),
            fee=observed(self.evm.call(address, "fee()", ["uint96"]), _str),
            total_assets=observed(self.evm.call(address, "totalAssets()", ["uint256"]), _str),
            supply_queue=supply_queue,
            withdraw_queue=withdraw_queue,
            allocations=allocations,
        )

    def allocation(self, vault: str, market_id: str) -> Allocation:
        config = self.evm.call(vault, "config(bytes32)", ["uint184", "bool", "uint64"], [market_id])
        position = self.evm.call(
            self.morpho,
            "position(bytes32,address)",
            ["uint256", "uint128", "uint128"],
            [market_id, vault],
        )
        state = self.evm.call(
            self.morpho,
            "market(bytes32)",
            ["uint128", "uint128", "uint128", "uint128", "uint128", "uint128"],
            [market_id],
        )
        shares = observed(position, _str)
        if position.ok and state.ok and position.values and state.values:
            total_assets, total_shares = int(str(state.values[0])), int(str(state.values[1]))
            assets = (
                int(str(position.values[0]))
                * (total_assets + VIRTUAL_ASSETS)
                // (total_shares + VIRTUAL_SHARES)
            )
            supply_assets = derived(
                str(assets),
                "supplyShares * (totalSupplyAssets + 1) / (totalSupplyShares + 1e6), rounded down, at lastUpdate",
                shares,
                observed(state, _str),
            )
        else:
            supply_assets = unknown("position() or market() did not answer", position, state)
        return Allocation(
            market_id=market_id,
            cap=observed(config, _str),
            enabled=observed(config, lambda v: bool(v[1])),
            removable_at=observed(config, lambda v: int(str(v[2]))),
            supply_shares=shares,
            supply_assets=supply_assets,
        )
