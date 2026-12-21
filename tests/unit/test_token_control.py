"""The token control reader: replayed recordings, and a hand-built chain for the edge cases."""

import json

import pytest

from riskdesk.adapters.evm import EvmReader, keccak256, selector
from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.adapters.morpho import PROXY_SLOTS, ZERO
from riskdesk.adapters.token_control import (
    DEFAULT_ADMIN_ROLE,
    MAX_DEPTH,
    MAX_ROLE_MEMBERS,
    NOBODY,
    ROLE_GRANTED,
    ROLE_REVOKED,
    SAFE_SENTINEL,
    ControlReader,
)
from riskdesk.app.services import open_chain
from riskdesk.schema.market_config import TokenControl, dumps
from tests.snapshots.record_tokens import HERE, ROLES, TOKENS, path_for
from tests.unit.fake_chain import Chain, addr, addresses, word

pytestmark = pytest.mark.unit

TOKEN = "0x" + "70" * 20
KEY = "0x" + "e0" * 20
_, EIP1967_IMPL, EIP1967_ADMIN = PROXY_SLOTS[0]


def reader(chain: Chain) -> ControlReader:
    return ControlReader(EvmReader(chain, 1, 100))


def safe(chain: Chain, address: str, threshold: int, owners: list[str], modules: list[str]) -> str:
    chain.contract(
        address, getThreshold__=word(threshold), getOwners__=word(32) + addresses(owners)
    )
    listed = word(64) + word(SAFE_SENTINEL) + addresses(modules)
    chain.getters[(address, selector("getModulesPaginated(address,uint256)").hex())] = listed
    return address


@pytest.mark.parametrize("chain_id,token", [t[:2] for t in TOKENS], ids=[t[2][:5] for t in TOKENS])
def test_replay_reproduces_the_recorded_document_byte_for_byte(chain_id, token):
    base = path_for(chain_id, token)
    meta = json.loads(base.with_suffix(".rpc.json").read_text())
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, meta["block"])
    assert dumps(ControlReader(evm).token(token)) == base.with_suffix(".control.json").read_text()


@pytest.mark.parametrize("chain_id,token,block", [r[:3] for r in ROLES], ids=["USR", "ftUSD"])
def test_replay_reproduces_the_role_event_documents_byte_for_byte(chain_id, token, block):
    base = path_for(chain_id, token)
    meta = json.loads(base.with_suffix(".roles.rpc.json").read_text())
    assert meta["block"] == block
    evm = open_chain(ReplayRpc(meta["requests"]), chain_id, block)
    document = ControlReader(evm).token(token, role_events=True)
    assert dumps(document) == base.with_suffix(".roles.json").read_text()
    assert sum(read.requests for read in document.role_events) <= evm.requests


def test_every_listed_token_is_recorded_and_valid_against_the_schema():
    assert {path_for(c, t).with_suffix(".control.json") for c, t, _ in TOKENS} == set(
        HERE.glob("*/*.control.json")
    )
    for path in HERE.glob("*/*.control.json"):
        text = path.read_text()
        assert dumps(TokenControl.model_validate_json(text)) == text


def test_an_address_with_no_code_the_zero_address_and_a_delegated_account():
    chain = Chain()
    chain.codes[addr(2)] = bytes.fromhex("ef0100") + bytes.fromhex("ab" * 20)
    control = reader(chain)
    assert control.account(KEY).kind == "eoa"
    assert control.account(ZERO).kind == "zero"
    delegated = control.account(addr(2))
    assert delegated.kind == "eoa_delegated" and "0x" + "ab" * 20 in delegated.note


def test_a_token_with_no_role_names_every_getter_that_did_not_answer():
    chain = Chain()
    chain.contract(TOKEN)
    document = reader(chain).token(TOKEN)
    assert document.controllers == [] and document.proxy.kind == "not_detected"
    assert "owner()" in document.not_found and "getRoleMemberCount(bytes32)" in document.not_found


def test_a_proxy_admin_contract_is_followed_to_its_owner():
    chain = Chain()
    chain.contract(TOKEN)
    chain.contract(addr(5), owner__=word(KEY))
    chain.slots[(TOKEN, EIP1967_IMPL)] = word(addr(9))
    chain.slots[(TOKEN, EIP1967_ADMIN)] = word(addr(5))
    [admin] = reader(chain).token(TOKEN).controllers
    assert (admin.role, admin.power, admin.account.kind) == ("proxy_admin", "upgrade", "contract")
    assert admin.account.controlled_by.kind == "eoa"
    assert admin.account.controlled_by.address == KEY


def test_a_proxy_with_an_empty_admin_slot_has_no_upgrade_controller():
    chain = Chain()
    chain.contract(TOKEN)
    chain.slots[(TOKEN, EIP1967_IMPL)] = word(addr(9))
    document = reader(chain).token(TOKEN)
    assert document.proxy.kind == "eip1967" and document.controllers == []


def test_a_safe_reports_threshold_signers_version_and_modules():
    chain = Chain()
    chain.contract(TOKEN, owner__=word(addr(7)))
    safe(chain, addr(7), 3, [addr(11), addr(12), addr(13), addr(14)], [addr(20)])
    [owner] = reader(chain).token(TOKEN).controllers
    account = owner.account
    assert (account.kind, account.threshold, len(account.owners)) == ("safe", 3, 4)
    assert account.modules == [addr(20)] and account.modules_complete is True
    assert account.version is None  # VERSION() did not answer


def test_a_safe_with_more_modules_than_one_page_says_the_list_is_not_complete():
    chain = Chain()
    safe(chain, addr(7), 2, [addr(11), addr(12)], [])
    more = word(64) + word(addr(21)) + addresses([addr(20), addr(21)])
    chain.getters[(addr(7), selector("getModulesPaginated(address,uint256)").hex())] = more
    account = reader(chain).account(addr(7))
    assert account.modules == [addr(20), addr(21)] and account.modules_complete is False


def test_a_safe_that_does_not_list_modules_says_so():
    chain = Chain()
    chain.contract(addr(7), getThreshold__=word(2), getOwners__=word(32) + addresses([addr(11)]))
    account = reader(chain).account(addr(7))
    assert account.kind == "safe" and account.modules is None and "did not answer" in account.note


@pytest.mark.parametrize("getter", ["getMinDelay__", "delay__"])
def test_a_timelock_is_recognised_by_either_delay_getter(getter):
    chain = Chain()
    chain.contract(addr(8), **{getter: word(172_800)})
    account = reader(chain).account(addr(8))
    assert (account.kind, account.delay_seconds) == ("timelock", 172_800)


def test_an_owner_cycle_ends_with_a_note_instead_of_looping():
    chain = Chain()
    chain.contract(addr(1), owner__=word(addr(2)))
    chain.contract(addr(2), owner__=word(addr(1)))
    account = reader(chain).account(addr(1))
    assert account.controlled_by.kind == "contract"
    assert account.controlled_by.controlled_by is None and "cycle" in account.controlled_by.note


def test_owner_is_not_followed_past_the_depth_limit():
    chain = Chain()
    for n in range(1, MAX_DEPTH + 3):
        chain.contract(addr(n), owner__=word(addr(n + 1)))
    account, depth = reader(chain).account(addr(1)), 0
    while account.controlled_by is not None:
        account, depth = account.controlled_by, depth + 1
    assert depth == MAX_DEPTH and "not followed" in account.note


def test_enumerable_default_admins_are_read_up_to_the_cap():
    chain = Chain()
    chain.contract(TOKEN)
    chain.getters[(TOKEN, selector("getRoleMemberCount(bytes32)").hex())] = word(25)
    chain.getters[(TOKEN, selector("getRoleMember(bytes32,uint256)").hex())] = lambda data: word(
        addr(100 + int(data[64:], 16))
    )
    document = reader(chain).token(TOKEN)
    members = document.controllers
    assert len(members) == MAX_ROLE_MEMBERS and "25 members" in document.incomplete[0]
    assert {m.role for m in members} == {"default_admin_role_member"}
    assert members[3].account.address == addr(103)


def test_every_account_cites_the_reads_that_classified_it():
    chain = Chain()
    chain.contract(addr(8), getMinDelay__=word(60))
    account = reader(chain).account(addr(8))
    calls = [e.call for e in account.evidence]
    assert calls[0] == "eth_getCode" and "getMinDelay()" in calls


# ----------------------------------------------------------------- role events

SERVICE = "0x" + keccak256(b"SERVICE_ROLE").hex()
MINTING = addr(0x30)  # a contract that holds the service role on the token


def role_event(contract: str, kind: str, role: str, member: str, block: int) -> dict[str, object]:
    return {
        "address": contract,
        "blockNumber": hex(block),
        "transactionHash": "0x" + f"{block:064x}",
        "topics": [kind, role, "0x" + word(member), "0x" + word(addr(1))],
    }


def chain_with_a_minting_contract() -> Chain:
    """A token whose only mint path is a role with no getter, held by a contract; one
    address with no code holds a role on that contract."""
    chain = Chain()
    chain.contract(TOKEN)
    chain.contract(MINTING)
    chain.created = {TOKEN: 40, MINTING: 60}
    chain.allowed[(TOKEN, selector("mint(address,uint256)").hex())] = {MINTING}
    chain.logs = [
        role_event(TOKEN, ROLE_GRANTED, SERVICE, MINTING, 61),
        role_event(TOKEN, ROLE_GRANTED, SERVICE, addr(0x31), 62),
        role_event(TOKEN, ROLE_REVOKED, SERVICE, addr(0x31), 70),
        role_event(MINTING, ROLE_GRANTED, SERVICE, KEY, 65),
    ]
    return chain


def test_without_role_events_a_role_with_no_getter_is_not_found():
    document = reader(chain_with_a_minting_contract()).token(TOKEN)
    assert document.controllers == [] and document.role_events is None


def test_role_events_list_the_holders_that_still_hold_and_test_who_can_mint():
    document = reader(chain_with_a_minting_contract()).token(TOKEN, role_events=True)
    minter, behind = document.controllers
    assert (minter.role, minter.power, minter.on) == ("SERVICE_ROLE", "mint", None)
    assert (minter.account.address, minter.account.kind) == (MINTING, "contract")
    # The grant that still stands, then the two mint simulations.
    assert minter.evidence[0].args == [SERVICE, MINTING, "block 61"]
    assert minter.evidence[1].error is None and "reverted" in minter.evidence[2].error
    assert (behind.role, behind.power, behind.on) == ("SERVICE_ROLE", "other", MINTING)
    assert (behind.account.address, behind.account.kind) == (KEY, "eoa")


def test_role_events_record_each_contract_read_its_first_block_and_the_cost():
    document = reader(chain_with_a_minting_contract()).token(TOKEN, role_events=True)
    token, minting = document.role_events
    assert (token.contract, token.from_block, token.events) == (TOKEN, 40, 3)
    assert (minting.contract, minting.from_block, minting.events) == (MINTING, 60, 1)
    # A bisection over 100 blocks and one log request each.
    assert 2 <= token.requests <= 9 and 2 <= minting.requests <= 9


def test_a_holder_that_cannot_mint_is_listed_and_its_own_roles_are_not_read():
    chain = chain_with_a_minting_contract()
    chain.allowed[(TOKEN, selector("mint(address,uint256)").hex())] = set()
    document = reader(chain).token(TOKEN, role_events=True)
    [holder] = document.controllers
    assert (holder.power, holder.account.address) == ("other", MINTING)
    assert [r.contract for r in document.role_events] == [TOKEN]


def test_a_token_anyone_can_mint_proves_nothing_about_a_holder():
    chain = chain_with_a_minting_contract()
    chain.allowed[(TOKEN, selector("mint(address,uint256)").hex())] = {MINTING, NOBODY}
    [holder] = reader(chain).token(TOKEN, role_events=True).controllers
    assert holder.power == "other"


def test_a_named_minter_role_needs_no_simulation_and_an_admin_already_listed_is_not_repeated():
    chain = Chain()
    chain.contract(TOKEN, owner__=word(addr(7)))
    safe(chain, addr(7), 3, [addr(11), addr(12), addr(13)], [])
    minter_role = "0x" + keccak256(b"MINTER_ROLE").hex()
    chain.logs = [
        role_event(TOKEN, ROLE_GRANTED, DEFAULT_ADMIN_ROLE, addr(7), 5),
        role_event(TOKEN, ROLE_GRANTED, minter_role, KEY, 6),
    ]
    owner, minter = reader(chain).token(TOKEN, role_events=True).controllers
    assert owner.role == "owner"
    assert (minter.role, minter.power, minter.account.kind) == ("MINTER_ROLE", "mint", "eoa")
    assert len(minter.evidence) == 1


def test_a_minter_named_by_a_getter_has_its_role_events_read_too():
    chain = Chain()
    chain.contract(TOKEN, minter__=word(MINTING))
    chain.contract(MINTING)
    chain.logs = [role_event(MINTING, ROLE_GRANTED, SERVICE, KEY, 9)]
    document = reader(chain).token(TOKEN, role_events=True)
    minter, behind = document.controllers
    assert (minter.role, minter.power) == ("minter", "mint")
    assert (behind.on, behind.account.address) == (MINTING, KEY)
    assert [r.contract for r in document.role_events] == [TOKEN, MINTING]
