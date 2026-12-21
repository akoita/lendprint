"""Morpho Vault V2: adapters, caps and timelocks, on recorded vaults and a hand-built chain."""

import json

import pytest

from riskdesk.adapters.morpho_vault_v2 import TIMELOCKED, encode_id, risk_id
from riskdesk.schema.market_config import SCHEMA_VERSION, Vault, VaultV2
from tests.snapshots.record import path_for
from tests.unit.test_morpho_reader import FakeChain, reader, word

pytestmark = pytest.mark.unit

HIGH_YIELD = (1, "0xbeeff2c5bf38f90e3482a8b19f12e5a6d2fca757")  # market + unknown adapter
ARCHITECT = (8453, "0x8effa741061aaa2d8a5012a9b09a2d31d8b628d7")  # Morpho Vault V1 adapter
VAULT = "0x" + "b2" * 20
ADAPTER = "0x" + "ad" * 20


def recorded(snapshot: tuple[int, str]) -> VaultV2:
    path = path_for(snapshot[0], "vault", snapshot[1]).with_suffix(".expected.json")
    return VaultV2.model_validate_json(path.read_text())


def test_an_id_is_the_hash_of_the_abi_encoding_the_contracts_use():
    encoded = encode_id("this", (0xAB).to_bytes(32, "big"))
    assert encoded.hex() == word(64) + word(0xAB) + word(4) + b"this".hex().ljust(64, "0")
    # The id a deployed adapter answers from adapterId(), as recorded on Ethereum.
    unknown = recorded(HIGH_YIELD).adapters.value[1]
    assert unknown.adapter_id.value == risk_id("this", int(unknown.address, 16).to_bytes(32, "big"))


def test_a_market_adapter_lists_its_markets_with_the_caps_that_bind_them():
    vault = recorded(HIGH_YIELD)
    market_adapter, other = vault.adapters.value
    assert (market_adapter.kind, other.kind) == ("morpho_market_v1", "unknown")
    markets = market_adapter.markets.value
    assert len(markets) == 10
    allocated = [int(m.cap.value.allocation.value) for m in markets]
    # The rebuilt ids are the vault's own: per-market allocations add up to the adapter's,
    # and each collateral's allocation is the sum over the markets that use it.
    assert sum(allocated) == int(market_adapter.cap.value.allocation.value)
    for cap in market_adapter.collateral_caps:
        token = cap.id_data.split(", ")[1].rstrip(")")
        shared = [
            a for m, a in zip(markets, allocated, strict=True) if m.collateral_token.value == token
        ]
        assert shared and sum(shared) == int(cap.allocation.value)
    assert {c.kind for c in market_adapter.collateral_caps} == {"collateral_token"}
    assert all(int(m.cap.value.absolute_cap.value) > 0 for m in markets)


def test_an_adapter_of_unknown_type_is_unknown_with_the_reads_that_failed():
    other = recorded(HIGH_YIELD).adapters.value[1]
    assert other.markets.status == "unknown" and other.morpho_vault_v1.status == "unknown"
    assert "not a Morpho Market V1 or Morpho Vault V1 adapter" in other.markets.reason
    assert any(e.error for e in other.markets.evidence)
    # What does answer is still reported: its id, its cap in the vault and what it holds.
    assert other.cap.status == "ok" and other.real_assets.value == "0"


def test_a_vault_v1_adapter_names_the_vault_it_deposits_into():
    vault = recorded(ARCHITECT)
    [adapter] = vault.adapters.value
    assert adapter.kind == "morpho_vault_v1"
    assert adapter.morpho_vault_v1.value == "0xbeefe94c8ad530842bfe7d8b397938ffc1cb83b2"
    assert adapter.markets.status == "unknown" and adapter.collateral_caps == []
    assert int(adapter.cap.value.absolute_cap.value) > 0


@pytest.mark.parametrize("snapshot", [HIGH_YIELD, ARCHITECT], ids=["ethereum", "base"])
def test_roles_and_timelocks_are_read_and_what_cannot_be_read_says_so(snapshot):
    vault = recorded(snapshot)
    assert vault.owner.status == vault.curator.status == "ok"
    assert vault.allocators.status == vault.sentinels.status == "unknown"
    assert "event log" in vault.allocators.reason
    assert [t.function for t in vault.timelocks] == list(TIMELOCKED)
    assert all(t.seconds.status == "ok" and t.abdicated.status == "ok" for t in vault.timelocks)
    assert not any(t.function.startswith("decreaseTimelock") for t in vault.timelocks)
    document = json.loads(
        path_for(*snapshot[:1], "vault", snapshot[1]).with_suffix(".expected.json").read_text()
    )
    assert document["schema_version"] == SCHEMA_VERSION


def v2_chain(extra: dict[tuple[str, str], str]) -> FakeChain:
    return FakeChain(
        {
            (VAULT, "adaptersLength()"): word(1),
            (VAULT, "adapters(uint256)"): word(ADAPTER),
            (VAULT, "owner()"): word("0x" + "01" * 20),
            **extra,
        }
    )


def test_an_adapter_that_answers_nothing_is_unknown_and_the_vault_still_reads():
    vault = reader(v2_chain({})).vault(VAULT)
    assert isinstance(vault, VaultV2)
    [adapter] = vault.adapters.value
    assert adapter.kind == "unknown"
    assert adapter.cap.status == "unknown" and "adapterId()" in adapter.cap.reason
    assert adapter.real_assets.status == "unknown"
    assert vault.curator.status == "unknown"  # a missing role is unknown, never the zero address


def test_an_adapter_of_another_vault_is_not_taken_for_this_vaults():
    chain = v2_chain(
        {
            (ADAPTER, "parentVault()"): word("0x" + "ee" * 20),
            (ADAPTER, "morphoVaultV1()"): word("0x" + "f1" * 20),
        }
    )
    [adapter] = reader(chain).vault(VAULT).adapters.value
    assert adapter.kind == "unknown"
    assert adapter.parent_vault.value == "0x" + "ee" * 20


def test_a_contract_that_is_neither_vault_kind_stays_unknown():
    vault = reader(FakeChain({})).vault(VAULT)
    assert isinstance(vault, Vault) and vault.kind == "unknown"
