"""Read a Morpho Vault V2 into the market configuration schema.

A Vault V2 holds no market list of its own: it allocates through *adapters*, and limits
them with caps keyed by ids. An id is the hash of what it limits: an adapter, a collateral
token, or one market of one adapter. The reader rebuilds each id from what it read, so the
document says what every cap is a cap on.

Two adapters are known: the Morpho Market V1 adapter (supplies to Morpho Blue markets) and
the Morpho Vault V1 adapter (deposits into one MetaMorpho vault). Any other adapter is
``unknown``, with the reads that failed as evidence.
"""

from __future__ import annotations

from riskdesk.adapters.evm import Read, keccak256, selector
from riskdesk.adapters.morpho import (
    MorphoReader,
    _str,
    derived,
    evidence,
    observed,
    unknown,
)
from riskdesk.schema.market_config import (
    AdapterMarket,
    Cap,
    Observed,
    Timelock,
    VaultAdapter,
    VaultV2,
)

# The curator functions a Vault V2 timelocks. ``decreaseTimelock`` is left out: it waits
# for the timelock of the function whose timelock it shortens, so it has none of its own.
TIMELOCKED = (
    "setIsAllocator(address,bool)",
    "setReceiveSharesGate(address)",
    "setSendSharesGate(address)",
    "setReceiveAssetsGate(address)",
    "setSendAssetsGate(address)",
    "setAdapterRegistry(address)",
    "addAdapter(address)",
    "removeAdapter(address)",
    "increaseTimelock(bytes4,uint256)",
    "abdicate(bytes4)",
    "setPerformanceFee(uint256)",
    "setManagementFee(uint256)",
    "setPerformanceFeeRecipient(address)",
    "setManagementFeeRecipient(address)",
    "increaseAbsoluteCap(bytes,uint256)",
    "increaseRelativeCap(bytes,uint256)",
    "setForceDeallocatePenalty(address,uint256)",
)
NOT_ENUMERABLE = (
    "the vault keeps {role} in a mapping with no list: they cannot be read from state, only "
    "from the vault's event log, which this reader does not scan"
)
MARKET_PARAMS = ["address", "address", "address", "address", "uint256"]


def _address_word(address: str) -> bytes:
    return int(address, 16).to_bytes(32, "big")


def encode_id(label: str, *words: bytes) -> bytes:
    """``abi.encode(label, words...)``: a string followed by static 32-byte values."""
    text = label.encode()
    padded = text.ljust(-(-len(text) // 32) * 32, b"\0")
    head = (32 * (1 + len(words))).to_bytes(32, "big") + b"".join(words)
    return head + len(text).to_bytes(32, "big") + padded


def risk_id(label: str, *words: bytes) -> str:
    return "0x" + keccak256(encode_id(label, *words)).hex()


class _V2:
    def __init__(self, reader: MorphoReader, vault: str):
        self.reader = reader
        self.evm = reader.evm
        self.vault = vault

    def cap(self, kind: str, risk: str, id_data: str) -> Cap:
        def read(getter: str) -> Observed[str]:
            return observed(self.evm.call(self.vault, getter, ["uint256"], [risk]), _str)

        return Cap(
            kind=kind,  # type: ignore[arg-type]
            id=risk,
            id_data=id_data,
            allocation=read("allocation(bytes32)"),
            absolute_cap=read("absoluteCap(bytes32)"),
            relative_cap=read("relativeCap(bytes32)"),
        )

    def adapter(self, address: str, collateral_caps: dict[str, Cap]) -> VaultAdapter:
        call = self.evm.call
        parent = call(address, "parentVault()", ["address"])
        adapter_id = call(address, "adapterId()", ["bytes32"])
        vault_v1 = call(address, "morphoVaultV1()", ["address"])
        morpho = call(address, "morpho()", ["address"])
        irm = call(address, "adaptiveCurveIrm()", ["address"])
        length = call(address, "marketIdsLength()", ["uint256"])
        ours = parent.ok and parent.values == (self.vault,)
        if ours and vault_v1.ok:
            kind = "morpho_vault_v1"
        elif ours and morpho.values == (self.reader.morpho,) and irm.ok and length.ok:
            kind = "morpho_market_v1"
        else:
            kind = "unknown"
        why = (
            "not a Morpho Market V1 or Morpho Vault V1 adapter of this vault: parentVault(), "
            "and morphoVaultV1() or morpho(), adaptiveCurveIrm() and marketIdsLength(), did "
            "not all answer as one would"
        )
        tried = [parent, vault_v1, morpho, irm, length]

        expected = risk_id("this", _address_word(address))
        if adapter_id.values == (expected,):
            cap: Observed[Cap] = derived(
                self.cap("adapter", expected, f'abi.encode("this", {address})'),
                'adapterId() equals keccak256(abi.encode("this", adapter))',
                observed(adapter_id),
            )
        else:
            cap = unknown(
                "adapterId() did not answer the id of this adapter, so its cap is not looked up",
                adapter_id,
            )

        markets: Observed[list[AdapterMarket]]
        new_collateral: list[Cap] = []
        if kind == "morpho_market_v1":
            markets, new_collateral = self.markets(address, length, collateral_caps)
        elif kind == "morpho_vault_v1":
            markets = unknown("a Morpho Vault V1 adapter holds vault shares, not markets")
        else:
            markets = unknown(why, *tried)
        return VaultAdapter(
            address=address,
            kind=kind,  # type: ignore[arg-type]
            code_hash=observed(self.evm.code_hash(address)),
            factory=observed(call(address, "factory()", ["address"])),
            parent_vault=observed(parent),
            adapter_id=observed(adapter_id),
            real_assets=observed(call(address, "realAssets()", ["uint256"]), _str),
            force_deallocate_penalty=observed(
                call(self.vault, "forceDeallocatePenalty(address)", ["uint256"], [address]), _str
            ),
            cap=cap,
            morpho_vault_v1=(
                observed(vault_v1)
                if kind == "morpho_vault_v1"
                else unknown("not a Morpho Vault V1 adapter", vault_v1)
            ),
            markets=markets,
            collateral_caps=new_collateral,
        )

    def markets(
        self, adapter: str, length: Read, collateral_caps: dict[str, Cap]
    ) -> tuple[Observed[list[AdapterMarket]], list[Cap]]:
        assert length.values is not None
        ids = [
            self.evm.call(adapter, "marketIds(uint256)", ["bytes32"], [i])
            for i in range(int(str(length.values[0])))
        ]
        if not all(read.ok for read in ids):
            return unknown("a marketIds entry did not answer", length, *ids), []
        markets: list[AdapterMarket] = []
        added: list[Cap] = []
        for read in ids:
            assert read.values is not None
            market_id = str(read.values[0])
            params = self.evm.call(
                self.reader.morpho, "idToMarketParams(bytes32)", MARKET_PARAMS, [market_id]
            )
            cap: Observed[Cap]
            if params.values:
                loan, collateral, oracle, irm, lltv = params.values
                words = [_address_word(str(a)) for a in (loan, collateral, oracle, irm)]
                words.append(int(str(lltv)).to_bytes(32, "big"))
                market_risk = risk_id("this/marketParams", _address_word(adapter), *words)
                cap = derived(
                    self.cap(
                        "market",
                        market_risk,
                        f'abi.encode("this/marketParams", {adapter}, params of {market_id})',
                    ),
                    'keccak256(abi.encode("this/marketParams", adapter, marketParams))',
                    observed(params),
                )
                token = str(collateral)
                if token not in collateral_caps:
                    collateral_caps[token] = self.cap(
                        "collateral_token",
                        risk_id("collateralToken", _address_word(token)),
                        f'abi.encode("collateralToken", {token})',
                    )
                    added.append(collateral_caps[token])
            else:
                cap = unknown("idToMarketParams() did not answer, so the id is not known", params)
            markets.append(
                AdapterMarket(
                    market_id=market_id,
                    collateral_token=observed(params, lambda v: str(v[1])),
                    expected_supply_assets=observed(
                        self.evm.call(
                            adapter, "expectedSupplyAssets(bytes32)", ["uint256"], [market_id]
                        ),
                        _str,
                    ),
                    cap=cap,
                )
            )
        return (
            Observed(status="ok", value=markets, evidence=[evidence(length), *map(evidence, ids)]),
            added,
        )

    def timelock(self, signature: str) -> Timelock:
        four = "0x" + selector(signature).hex()
        return Timelock(
            function=signature,
            selector=four,
            seconds=observed(
                self.evm.call(self.vault, "timelock(bytes4)", ["uint256"], [four]), _str
            ),
            abdicated=observed(self.evm.call(self.vault, "abdicated(bytes4)", ["bool"], [four])),
        )


def read_vault_v2(reader: MorphoReader, address: str, adapters_len: Read) -> VaultV2:
    """``adapters_len`` is the ``adaptersLength()`` read that identified the vault."""
    evm, v2 = reader.evm, _V2(reader, address)
    assert adapters_len.values is not None

    def one(getter: str, kind: str = "address") -> Observed[str]:
        return observed(evm.call(address, getter, [kind]), _str)

    listed = [
        evm.call(address, "adapters(uint256)", ["address"], [i])
        for i in range(int(str(adapters_len.values[0])))
    ]
    adapters: Observed[list[VaultAdapter]]
    if all(read.ok for read in listed):
        collateral_caps: dict[str, Cap] = {}
        adapters = Observed(
            status="ok",
            value=[v2.adapter(str(r.values[0]), collateral_caps) for r in listed if r.values],
            evidence=[evidence(adapters_len), *map(evidence, listed)],
        )
    else:
        adapters = unknown("an adapters entry did not answer", adapters_len, *listed)
    return VaultV2(
        chain_id=evm.chain_id,
        block=evm.block,
        address=address,
        morpho=reader.morpho,
        asset=one("asset()"),
        name=reader._text(address, "name()"),
        symbol=reader._text(address, "symbol()"),
        owner=one("owner()"),
        curator=one("curator()"),
        allocators=unknown(NOT_ENUMERABLE.format(role="allocators")),
        sentinels=unknown(NOT_ENUMERABLE.format(role="sentinels")),
        total_assets=one("totalAssets()", "uint256"),
        adapter_registry=one("adapterRegistry()"),
        liquidity_adapter=one("liquidityAdapter()"),
        receive_shares_gate=one("receiveSharesGate()"),
        send_shares_gate=one("sendSharesGate()"),
        receive_assets_gate=one("receiveAssetsGate()"),
        send_assets_gate=one("sendAssetsGate()"),
        performance_fee=one("performanceFee()", "uint96"),
        performance_fee_recipient=one("performanceFeeRecipient()"),
        management_fee=one("managementFee()", "uint96"),
        management_fee_recipient=one("managementFeeRecipient()"),
        max_rate=one("maxRate()", "uint64"),
        adapters=adapters,
        timelocks=[v2.timelock(signature) for signature in TIMELOCKED],
    )
