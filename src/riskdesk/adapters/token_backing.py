"""Read what a token says it converts into, layer by layer, into a ``TokenBacking`` document.

The walk starts at the token and asks each layer which token it wraps:

- ``SY()``: a Pendle principal token, redeemable into its standardized-yield token.
- ``yieldToken()``: a wrapper; a Pendle standardized-yield token when ``assetInfo()`` answers
  too. Asked before ``asset()``, which such a token also answers with the asset one layer
  further down.
- ``asset()``: an ERC-4626 vault share.
- ``stETH()``, ``eETH()``, ``underlying()``: a wrapper.

It stops when no getter answers, when it meets a token twice (a cycle), or after
``MAX_LAYERS`` layers. Each layer also records the rate its own contract states, the
bridges it names, and, for a MetaMorpho vault, the markets in its withdraw queue.

Only what a contract says about itself is read. A reserve held off chain, or backing a
token does not name through one of these getters, is not seen.
"""

from __future__ import annotations

from riskdesk.adapters.evm import EvmReader, Read
from riskdesk.adapters.morpho import ZERO, MorphoReader, evidence
from riskdesk.schema.market_config import Bridge, Evidence, Layer, TokenBacking

#: getter -> layer kind, tried in this order; the first that answers names the underlying.
UNDERLYING_GETTERS: tuple[tuple[str, str], ...] = (
    ("SY()", "pendle_pt"),
    ("yieldToken()", "wrapper"),  # a Pendle standardized-yield token when assetInfo() answers
    ("asset()", "vault_share"),
    ("stETH()", "wrapper"),
    ("eETH()", "wrapper"),
    ("underlying()", "wrapper"),
)
#: Rate getters that take no argument and answer underlying units per token, scaled 1e18.
WRAPPER_RATES = ("stEthPerToken()", "getRate()", "exchangeRate()")
#: Layers read below and including the token itself.
MAX_LAYERS = 6
#: MetaMorpho allows at most 30 markets in a withdraw queue.
MAX_QUEUE = 30
WAD = 10**18


def _address(read: Read) -> str | None:
    if not read.values:
        return None
    value = str(read.values[0])
    return None if value == ZERO else value


def _number(read: Read) -> str | None:
    return str(read.values[0]) if read.values else None


class BackingReader:
    def __init__(self, evm: EvmReader):
        self.evm = evm
        self._morpho = MorphoReader(evm)

    def token(self, address: str) -> TokenBacking:
        address = address.lower()
        layers: list[Layer] = []
        seen: set[str] = set()
        cycle: str | None = None
        current: str | None = address
        while current is not None and len(layers) < MAX_LAYERS:
            if current in seen:
                cycle, current = current, None
                break
            seen.add(current)
            layer = self.layer(current)
            layers.append(layer)
            current = layer.underlying
        return TokenBacking(
            chain_id=self.evm.chain_id,
            block=self.evm.block,
            token=address,
            layers=layers,
            cycle=cycle,
            truncated=current is not None,
        )

    def layer(self, address: str) -> Layer:
        call = self.evm.call
        decimals = call(address, "decimals()", ["uint8"])
        supply = call(address, "totalSupply()", ["uint256"])
        cites: list[Evidence] = [evidence(decimals), evidence(supply)]
        kind, via, underlying = "end", None, None
        for getter, name in UNDERLYING_GETTERS:
            read = call(address, getter, ["address"])
            cites.append(evidence(read))
            found = _address(read)
            if found is not None and found != address:
                kind, via, underlying = name, getter, found
                break
        if via == "yieldToken()":
            info = call(address, "assetInfo()", ["uint8", "address", "uint8"])
            cites.append(evidence(info))
            if info.values:
                kind = "pendle_sy"
        places = int(str(decimals.values[0])) if decimals.values else None
        rate: Read | None = None
        total_assets: str | None = None
        expiry: int | None = None
        if kind == "vault_share":
            assets = call(address, "totalAssets()", ["uint256"])
            cites.append(evidence(assets))
            total_assets = _number(assets)
            if places is not None:
                rate = call(address, "convertToAssets(uint256)", ["uint256"], [10**places])
        elif kind == "pendle_pt":
            matures = call(address, "expiry()", ["uint256"])
            cites.append(evidence(matures))
            expiry = int(str(matures.values[0])) if matures.values else None
        elif kind in ("wrapper", "pendle_sy"):
            for getter in WRAPPER_RATES:
                rate = call(address, getter, ["uint256"])
                if rate.values:
                    break
                cites.append(evidence(rate))
        if rate is not None:
            cites.append(evidence(rate))
        return Layer(
            address=address,
            symbol=self._morpho._text(address, "symbol()").value,
            decimals=places,
            kind=kind,  # type: ignore[arg-type]
            via=via,
            underlying=underlying,
            rate=_number(rate) if rate is not None else None,
            rate_call=rate.call if rate is not None and rate.values else None,
            total_supply=_number(supply),
            total_assets=total_assets,
            expiry=expiry,
            bridges=self._bridges(address),
            morpho_markets=self._queue(address),
            evidence=cites,
        )

    def _bridges(self, address: str) -> list[Bridge]:
        call = self.evm.call
        found: list[Bridge] = []
        endpoint = call(address, "endpoint()", ["address"])
        if _address(endpoint):
            # A LayerZero token names itself in token(); an adapter names the token it locks.
            inner = call(address, "token()", ["address"])
            found.append(
                Bridge(
                    kind="layerzero",
                    address=str(_address(endpoint)),
                    evidence=[evidence(endpoint), evidence(inner)],
                )
            )
        ccip = call(address, "getCCIPAdmin()", ["address"])
        if _address(ccip):
            found.append(
                Bridge(kind="ccip", address=str(_address(ccip)), evidence=[evidence(ccip)])
            )
        bridge = call(address, "bridge()", ["address"])
        remote = call(address, "remoteToken()", ["address"])
        if _address(bridge):
            found.append(
                Bridge(
                    kind="op_standard" if _address(remote) else "custom",
                    address=str(_address(bridge)),
                    remote_token=_address(remote),
                    evidence=[evidence(bridge), evidence(remote)],
                )
            )
        return found

    def _queue(self, address: str) -> list[str] | None:
        length = self.evm.call(address, "withdrawQueueLength()", ["uint256"])
        if not length.values:
            return None
        count = min(int(str(length.values[0])), MAX_QUEUE)
        reads = self.evm.calls(
            address, "withdrawQueue(uint256)", ["bytes32"], [[i] for i in range(count)]
        )
        return [str(r.values[0]) for r in reads if r.values]
