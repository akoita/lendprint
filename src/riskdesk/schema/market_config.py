"""The market configuration schema: one fixed, versioned shape for every later check.

Every field is an ``Observed`` value: the value, whether the reader could establish it, and
the evidence it came from. An unknown pattern is ``status="unknown"`` with the raw evidence,
never a guess. Integers that can exceed 2**53 are decimal strings, so JSON consumers in any
language read them exactly.
"""

from __future__ import annotations

import json
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict

SCHEMA_VERSION = "1.10.0"  # also the Literal default on Market and Vault

T = TypeVar("T")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Evidence(_Model):
    """One read: where, what, and the raw answer. ``kind`` says how it was read."""

    kind: Literal["eth_call", "storage", "code", "derived", "constant"]
    address: str | None = None
    call: str
    args: list[str] = []
    raw: str | None = None
    error: str | None = None


class Observed(_Model, Generic[T]):
    """A value with its provenance. ``unknown`` carries a reason and the raw evidence."""

    status: Literal["ok", "unknown"]
    value: T | None = None
    reason: str | None = None
    evidence: list[Evidence] = []


class Proxy(_Model):
    """A proxy found through a known storage slot. ``not_detected`` is not proof of none."""

    kind: Literal["eip1967", "zeppelinos", "not_detected"]
    implementation: Observed[str]
    admin: Observed[str]


class Token(_Model):
    address: str
    symbol: Observed[str]
    name: Observed[str]
    decimals: Observed[int]
    code_hash: Observed[str]
    proxy: Proxy
    owner: Observed[str]
    pausable: Observed[bool]
    paused: Observed[bool]
    blacklist: Observed[bool]


class LatestRound(_Model):
    round_id: str
    answer: str
    started_at: int
    updated_at: int
    answered_in_round: str


class UpdateGaps(_Model):
    """Seconds between consecutive updates over the feed's most recent rounds, newest first.

    Measured, not stated: a feed that updated early on a price move shows a gap shorter
    than its heartbeat, so ``max_seconds`` is a lower bound on how long it can stay silent.
    """

    gaps_seconds: list[int]
    max_seconds: int


class PendlePool(_Model):
    """The Pendle market a PT oracle takes its TWAP from, and what that market holds.

    ``oracle`` is the Pendle oracle that names the market: the feed itself, or the oracle a
    wrapper feed keeps in its first storage slot. Reserves are in each token's base units.
    """

    oracle: str
    market: str
    twap_seconds: int
    pt: str
    sy: str
    expiry: int
    expired: bool
    pt_reserve: str
    sy_reserve: str


class Feed(_Model):
    """One AggregatorV3-compatible price feed and what lies beneath it."""

    role: Literal["base_feed_1", "base_feed_2", "quote_feed_1", "quote_feed_2"]
    address: str
    kind: Literal["chainlink_proxy", "aggregator_v3", "unknown"]
    description: Observed[str]
    decimals: Observed[int]
    latest_round: Observed[LatestRound]
    aggregator: Observed[str]
    heartbeat_seconds: Observed[int]
    deviation_bps: Observed[int]
    update_gaps: Observed[UpdateGaps]
    pool: Observed[PendlePool]


class VaultLeg(_Model):
    """An ERC-4626 vault the oracle converts through, and the sample size it converts."""

    role: Literal["base_vault", "quote_vault"]
    address: str
    conversion_sample: str
    asset: Observed[str]
    asset_symbol: Observed[str]
    asset_decimals: Observed[int]
    convert_to_assets: Observed[str]


class Oracle(_Model):
    address: str
    kind: Literal["morpho_chainlink_v1", "morpho_chainlink_v2", "unknown"]
    code_hash: Observed[str]
    price: Observed[str]
    scale_factor: Observed[str]
    fixed_price: Observed[bool]
    feeds: list[Feed]
    vaults: list[VaultLeg]


class InterestRateModel(_Model):
    address: str
    kind: Literal["adaptive_curve", "unknown"]
    code_hash: Observed[str]
    rate_at_target: Observed[str]


class MarketState(_Model):
    total_supply_assets: Observed[str]
    total_supply_shares: Observed[str]
    total_borrow_assets: Observed[str]
    total_borrow_shares: Observed[str]
    last_update: Observed[int]
    fee: Observed[str]
    utilization_wad: Observed[str]
    available_liquidity: Observed[str]


class Market(_Model):
    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    protocol: Literal["morpho_blue"] = "morpho_blue"
    morpho: str
    market_id: str
    loan_token: Token
    collateral_token: Token
    oracle: Oracle
    irm: InterestRateModel
    lltv: Observed[str]
    state: MarketState


class Allocation(_Model):
    market_id: str
    cap: Observed[str]
    enabled: Observed[bool]
    removable_at: Observed[int]
    supply_shares: Observed[str]
    supply_assets: Observed[str]


class Vault(_Model):
    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    kind: Literal["metamorpho", "unknown"]
    address: str
    morpho: str
    asset: Observed[str]
    name: Observed[str]
    symbol: Observed[str]
    owner: Observed[str]
    curator: Observed[str]
    guardian: Observed[str]
    timelock_seconds: Observed[int]
    fee: Observed[str]
    total_assets: Observed[str]
    supply_queue: Observed[list[str]]
    withdraw_queue: Observed[list[str]]
    allocations: list[Allocation]


class Cap(_Model):
    """One Vault V2 risk id: what it hashes, and what the vault holds and allows under it.

    ``relative_cap`` is a share of the vault's assets in WAD; 1e18 means no relative cap.
    """

    kind: Literal["adapter", "collateral_token", "market"]
    id: str
    id_data: str
    allocation: Observed[str]
    absolute_cap: Observed[str]
    relative_cap: Observed[str]


class AdapterMarket(_Model):
    """A Morpho Blue market a Vault V2 market adapter supplies to."""

    market_id: str
    collateral_token: Observed[str]
    expected_supply_assets: Observed[str]
    cap: Observed[Cap]


class VaultAdapter(_Model):
    """One adapter of a Vault V2. An adapter the reader does not know is ``unknown``."""

    address: str
    kind: Literal["morpho_market_v1", "morpho_vault_v1", "unknown"]
    code_hash: Observed[str]
    factory: Observed[str]
    parent_vault: Observed[str]
    adapter_id: Observed[str]
    real_assets: Observed[str]
    force_deallocate_penalty: Observed[str]
    cap: Observed[Cap]
    morpho_vault_v1: Observed[str]
    markets: Observed[list[AdapterMarket]]
    collateral_caps: list[Cap]


class Timelock(_Model):
    """How long a curator must wait before one Vault V2 function, and whether it gave it up."""

    function: str
    selector: str
    seconds: Observed[str]
    abdicated: Observed[bool]


class VaultV2(_Model):
    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    kind: Literal["morpho_vault_v2"] = "morpho_vault_v2"
    address: str
    morpho: str
    asset: Observed[str]
    name: Observed[str]
    symbol: Observed[str]
    owner: Observed[str]
    curator: Observed[str]
    allocators: Observed[list[str]]
    sentinels: Observed[list[str]]
    total_assets: Observed[str]
    adapter_registry: Observed[str]
    liquidity_adapter: Observed[str]
    receive_shares_gate: Observed[str]
    send_shares_gate: Observed[str]
    receive_assets_gate: Observed[str]
    send_assets_gate: Observed[str]
    performance_fee: Observed[str]
    performance_fee_recipient: Observed[str]
    management_fee: Observed[str]
    management_fee_recipient: Observed[str]
    max_rate: Observed[str]
    adapters: Observed[list[VaultAdapter]]
    timelocks: list[Timelock]


class Round(_Model):
    """One past update of a feed, as ``getRoundData`` answers it."""

    round_id: str
    answer: str
    updated_at: int


class FeedHistory(_Model):
    """A feed's recent updates, read once at one block so checks can run on them offline.

    ``rounds`` holds every readable round of the feed's current phase updated within
    ``window_seconds`` before ``block_timestamp``, oldest first. ``complete`` is false when
    the series starts later than the window: the phase is younger, or the round cap cut it.
    """

    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    block_timestamp: int
    kind: Literal["feed_history"] = "feed_history"
    feed: str
    description: Observed[str]
    latest_round: Observed[LatestRound]
    window_seconds: int
    complete: bool
    missing_rounds: int
    rounds: Observed[list[Round]]


class Account(_Model):
    """What kind of thing holds a role, read from chain state.

    ``eoa`` is an address with no code: one key as far as the chain shows. It may be an MPC
    or custody wallet; nothing on chain says so. ``controlled_by`` follows ``owner()`` of a
    contract the reader does not recognise, up to a depth limit.
    """

    address: str
    kind: Literal["zero", "eoa", "eoa_delegated", "safe", "timelock", "contract"]
    threshold: int | None = None
    owners: list[str] | None = None
    modules: list[str] | None = None
    modules_complete: bool | None = None
    version: str | None = None
    delay_seconds: int | None = None
    controlled_by: Account | None = None
    note: str | None = None
    evidence: list[Evidence] = []


class Controller(_Model):
    """One role and the account that holds it.

    ``on`` is the contract the role is held on when that is not the token: a contract
    that itself holds a role on the token. What such a role allows there is not read.
    """

    role: str
    power: Literal["upgrade", "admin", "mint", "freeze", "other"]
    account: Account
    on: str | None = None
    evidence: list[Evidence] = []


class RoleEvents(_Model):
    """One contract's ``RoleGranted`` and ``RoleRevoked`` events, read from its first block
    with code to the document's block. ``requests`` is what the read cost."""

    contract: str
    from_block: int
    events: int
    requests: int


class TokenControl(_Model):
    """Who can change a token: its proxy, its roles, and what kind of account holds each.

    ``not_found`` names the role getters that did not answer. A token can have roles this
    reader does not know, so an empty ``controllers`` list is not proof of no control.
    """

    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    kind: Literal["token_control"] = "token_control"
    token: str
    symbol: Observed[str]
    proxy: Proxy
    controllers: list[Controller]
    not_found: list[str]
    #: What was cut short, in words: a list longer than the reader's cap.
    incomplete: list[str] = []
    #: The contracts whose role events were read. ``None``: the read was not asked for,
    #: so a role with no getter and no enumeration is not in ``controllers``.
    role_events: list[RoleEvents] | None = None


def dumps(model: BaseModel) -> str:
    """Canonical JSON: sorted keys, two-space indent, trailing newline. Same input, same bytes."""
    return (
        json.dumps(model.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=False)
        + "\n"
    )


class Bridge(_Model):
    """A way the token's supply can be created by a message from another chain."""

    #: ``op_standard`` names its bridge and its remote token; ``custom`` names a bridge only.
    kind: Literal["layerzero", "ccip", "op_standard", "custom"]
    #: The endpoint, the CCIP admin or the bridge contract the token names.
    address: str
    #: The token on the other chain, where the token names one.
    remote_token: str | None = None
    evidence: list[Evidence] = []


class Layer(_Model):
    """One token in a backing chain and the token it says it converts into.

    ``kind`` comes from the getter that named the underlying token: ``vault_share``
    (``asset()``), ``wrapper`` (``stETH()``, ``eETH()``, ``underlying()``), ``pendle_pt``
    (``SY()``), ``pendle_sy`` (``yieldToken()``). ``end`` means no known getter answered:
    the walk stops there, which is not proof that nothing backs the token.
    """

    address: str
    symbol: str | None
    decimals: int | None
    kind: Literal["vault_share", "wrapper", "pendle_pt", "pendle_sy", "end"]
    via: str | None = None
    underlying: str | None = None
    #: What the layer's own rate call answered, unscaled, and the call. A vault share
    #: answers underlying base units per whole share; the wrapper getters answer 1e18-scaled.
    rate: str | None = None
    rate_call: str | None = None
    total_supply: str | None = None
    total_assets: str | None = None
    expiry: int | None = None
    bridges: list[Bridge] = []
    #: For a MetaMorpho vault: the markets in its withdraw queue.
    morpho_markets: list[str] | None = None
    evidence: list[Evidence] = []


class TokenBacking(_Model):
    """What a token says it converts into, layer by layer, top first.

    ``cycle`` names a token the walk met twice. ``truncated`` is true when the walk
    stopped at the reader's depth limit with an underlying token still unread.
    """

    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    kind: Literal["token_backing"] = "token_backing"
    token: str
    layers: list[Layer]
    cycle: str | None = None
    truncated: bool = False


class SupplyEvent(_Model):
    """One mint or burn: a ``Transfer`` from or to the zero address."""

    block: int
    transaction: str
    #: The receiver of a mint, or the holder whose tokens were burned.
    account: str
    amount: str


class SupplyFlow(_Model):
    """Every mint, or every burn, in the window: how many, how much, and the largest ones."""

    count: int
    total: str
    largest: list[SupplyEvent]


class TokenSupply(_Model):
    """A token's mints and burns between two blocks, read from its ``Transfer`` logs.

    A token that creates supply without a ``Transfer`` from the zero address (a rebase, or
    an older token with its own event) shows no mint here: ``total_supply`` still moves.
    """

    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    block_timestamp: int
    kind: Literal["token_supply"] = "token_supply"
    token: str
    symbol: Observed[str]
    decimals: Observed[int]
    total_supply: Observed[str]
    from_block: int
    from_timestamp: int
    mints: SupplyFlow
    burns: SupplyFlow


class Pool(_Model):
    """One Uniswap v3 pool the factory names for a pair and a fee tier."""

    address: str
    token_in: str
    token_out: str
    #: The pool's fee in hundredths of a basis point: 500 is 0.05%.
    fee: int


class Swap(_Model):
    """One pool of a route, with what the quoter answered for it."""

    pool: str
    token_in: str
    token_out: str
    fee: int
    amount_in: str
    amount_out: str
    evidence: list[Evidence] = []


class SaleQuote(_Model):
    """Selling ``amount_in`` of the collateral for the loan token at the block.

    ``oracle_value`` is what the market's oracle says that collateral is worth, in loan
    token base units. ``amount_out`` is the best answer among the routes quoted, with
    ``route`` the pools it went through; ``None`` and empty when no route answered.
    """

    #: The sale's size: the oracle value of the collateral sold, in basis points of the
    #: market's borrow.
    size_bps: int
    amount_in: str
    oracle_value: str
    amount_out: str | None
    route: list[Swap]


class MarketQuote(_Model):
    """What selling a market's collateral for its loan token returns, at one block.

    Quotes come from Uniswap v3 pools only: the direct pools of the pair and one hop
    through each token in ``hubs``. Other venues, and redeeming the collateral with its
    issuer, are not read. ``pools`` lists every pool found, quoted or not.
    """

    schema_version: Literal["1.10.0"] = "1.10.0"
    chain_id: int
    block: int
    kind: Literal["market_quote"] = "market_quote"
    market_id: str
    collateral_token: str
    loan_token: str
    venue: Literal["uniswap_v3"] = "uniswap_v3"
    factory: str
    quoter: str
    hubs: list[str]
    total_borrow_assets: Observed[str]
    #: The market oracle's ``price()``: loan base units per collateral base unit, times 1e36.
    oracle_price: Observed[str]
    pools: list[Pool]
    quotes: list[SaleQuote]


def json_schema() -> str:
    """The exported JSON Schema for the eight documents."""
    defs: dict[str, Any] = {}
    schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": f"riskdesk market configuration {SCHEMA_VERSION}",
        "oneOf": [
            {"$ref": "#/$defs/Market"},
            {"$ref": "#/$defs/Vault"},
            {"$ref": "#/$defs/VaultV2"},
            {"$ref": "#/$defs/FeedHistory"},
            {"$ref": "#/$defs/TokenControl"},
            {"$ref": "#/$defs/TokenBacking"},
            {"$ref": "#/$defs/TokenSupply"},
            {"$ref": "#/$defs/MarketQuote"},
        ],
        "$defs": defs,
    }
    for model in (
        Market,
        Vault,
        VaultV2,
        FeedHistory,
        TokenControl,
        TokenBacking,
        TokenSupply,
        MarketQuote,
    ):
        part = model.model_json_schema(ref_template="#/$defs/{model}")
        defs.update(part.pop("$defs", {}))
        defs[model.__name__] = part
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"
