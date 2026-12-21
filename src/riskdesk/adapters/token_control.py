"""Read who controls a token into a ``TokenControl`` document.

Three questions per token, answered from chain state at one block:

1. Is it a proxy, and which address can change its code?
2. Which roles does it expose (owner, minter, pauser, ...), and who holds each?
3. What kind of account is each holder: an address with no code, a Safe (threshold, signers,
   modules), a timelock (delay), or a contract the reader does not recognise?

Only the getters listed in ``ROLE_GETTERS`` and enumerable OpenZeppelin ``AccessControl``
admins are read by default. A role behind any other interface is not found, and the
document names every getter that did not answer.

With ``role_events`` the reader also replays the token's ``RoleGranted`` and
``RoleRevoked`` events from its first block, which lists the holders of every
``AccessControl`` role, enumerable or not. A holder that can mint and is a contract has
its own role events read the same way, one contract deep. This read costs one log request
per 10,000 blocks of the contract's life, so it is asked for, not the default.
"""

from __future__ import annotations

from riskdesk.adapters.evm import EvmReader, Read, keccak256
from riskdesk.adapters.morpho import ZERO, MorphoReader, evidence
from riskdesk.schema.market_config import (
    Account,
    Controller,
    Evidence,
    RoleEvents,
    TokenControl,
)

# getter -> (role name, what the role can do)
ROLE_GETTERS: dict[str, tuple[str, str]] = {
    "owner()": ("owner", "admin"),
    "defaultAdmin()": ("default_admin", "admin"),
    "authority()": ("authority", "admin"),
    "masterMinter()": ("master_minter", "mint"),
    "minter()": ("minter", "mint"),
    "supplyController()": ("supply_controller", "mint"),
    "pauser()": ("pauser", "freeze"),
    "blacklister()": ("blacklister", "freeze"),
    "rescuer()": ("rescuer", "other"),
}
DEFAULT_ADMIN_ROLE = "0x" + "00" * 32
ROLE_GRANTED = "0x" + keccak256(b"RoleGranted(bytes32,address,address)").hex()
ROLE_REVOKED = "0x" + keccak256(b"RoleRevoked(bytes32,address,address)").hex()
#: Role names in common use: hash -> (name, what the role can do on a token). A name alone
#: decides only the powers the name states; any other role is tested by ``_can_mint``.
ROLE_NAMES: dict[str, tuple[str, str]] = {
    DEFAULT_ADMIN_ROLE: ("DEFAULT_ADMIN_ROLE", "admin"),
    **{
        "0x" + keccak256(name.encode()).hex(): (name, power)
        for name, power in (
            ("MINTER_ROLE", "mint"),
            ("PAUSER_ROLE", "freeze"),
            ("UPGRADER_ROLE", "other"),
            ("BURNER_ROLE", "other"),
            ("SERVICE_ROLE", "other"),
            ("OPERATOR_ROLE", "other"),
            ("MANAGER_ROLE", "other"),
        )
    },
}
#: An address that holds no role anywhere: the mint test must fail from it.
NOBODY = "0x" + "00" * 18 + "dead"
#: How many minting contracts have their own role events read.
MAX_ROLE_CONTRACTS = 8
MAX_ROLE_MEMBERS = 10
#: How far ``owner()`` is followed through contracts the reader does not recognise.
MAX_DEPTH = 3
SAFE_SENTINEL = "0x" + "00" * 19 + "01"
SAFE_MODULE_PAGE = 10
EIP7702_PREFIX = bytes.fromhex("ef0100")


class ControlReader:
    def __init__(self, evm: EvmReader):
        self.evm = evm
        self._accounts: dict[str, Account] = {}

    def token(self, address: str, role_events: bool = False) -> TokenControl:
        address = address.lower()
        morpho = MorphoReader(self.evm)
        proxy = morpho.proxy(address)
        controllers: list[Controller] = []
        not_found: list[str] = []
        admin = proxy.admin.value if proxy.admin.status == "ok" else None
        if proxy.kind != "not_detected" and admin not in (None, ZERO):
            controllers.append(
                Controller(
                    role="proxy_admin",
                    power="upgrade",
                    account=self.account(str(admin)),
                    evidence=proxy.admin.evidence,
                )
            )
        for getter, (role, power) in ROLE_GETTERS.items():
            read = self.evm.call(address, getter, ["address"])
            if not read.values:
                not_found.append(getter)
                continue
            controllers.append(
                Controller(
                    role=role,
                    power=power,  # type: ignore[arg-type]
                    account=self.account(str(read.values[0])),
                    evidence=[evidence(read)],
                )
            )
        count = self.evm.call(
            address, "getRoleMemberCount(bytes32)", ["uint256"], [DEFAULT_ADMIN_ROLE]
        )
        incomplete: list[str] = []
        if count.values:
            total = int(str(count.values[0]))
            if total > MAX_ROLE_MEMBERS:
                incomplete.append(
                    f"DEFAULT_ADMIN_ROLE has {total} members; the first {MAX_ROLE_MEMBERS} were read"
                )
            for i in range(min(total, MAX_ROLE_MEMBERS)):
                member = self.evm.call(
                    address,
                    "getRoleMember(bytes32,uint256)",
                    ["address"],
                    [DEFAULT_ADMIN_ROLE, i],
                )
                if member.values:
                    controllers.append(
                        Controller(
                            role="default_admin_role_member",
                            power="admin",
                            account=self.account(str(member.values[0])),
                            evidence=[evidence(count), evidence(member)],
                        )
                    )
        else:
            not_found.append("getRoleMemberCount(bytes32)")
        events = self._event_roles(address, controllers, incomplete) if role_events else None
        return TokenControl(
            chain_id=self.evm.chain_id,
            block=self.evm.block,
            token=address,
            symbol=morpho._text(address, "symbol()"),
            proxy=proxy,
            controllers=controllers,
            not_found=not_found,
            incomplete=incomplete,
            role_events=events,
        )

    def _event_roles(
        self, token: str, controllers: list[Controller], incomplete: list[str]
    ) -> list[RoleEvents]:
        """Add the role holders the token's events show, then those of each contract among
        them that can mint. Returns what was read."""
        read, holders = self._replay(token)
        done = [read] if read else []
        known = {(c.power, c.account.address) for c in controllers}
        # Contracts a getter already named as minters are followed like the ones found here.
        minters = [
            c.account.address
            for c in controllers
            if c.power == "mint" and c.account.kind == "contract"
        ]
        for role, members in holders.items():
            name, named_power = ROLE_NAMES.get(role, (f"role {role[:10]}", "other"))
            if len(members) > MAX_ROLE_MEMBERS:
                incomplete.append(
                    f"{name} has {len(members)} holders; the first {MAX_ROLE_MEMBERS} were read"
                )
            for member, cite in members[:MAX_ROLE_MEMBERS]:
                cites = [cite]
                power = named_power
                if power == "other":
                    tests = self._can_mint(token, member)
                    cites += [evidence(t) for t in tests]
                    power = "mint" if tests[0].ok and not tests[1].ok else "other"
                if (power, member) in known:
                    continue
                account = self.account(member)
                controllers.append(
                    Controller(role=name, power=power, account=account, evidence=cites)  # type: ignore[arg-type]
                )
                if power == "mint" and account.kind == "contract" and member not in minters:
                    minters.append(member)
        if len(minters) > MAX_ROLE_CONTRACTS:
            incomplete.append(
                f"{len(minters)} contracts can mint; the roles of the first "
                f"{MAX_ROLE_CONTRACTS} were read"
            )
        for contract in minters[:MAX_ROLE_CONTRACTS]:
            read, holders = self._replay(contract)
            if read:
                done.append(read)
            for role, members in holders.items():
                name = ROLE_NAMES.get(role, (f"role {role[:10]}", "other"))[0]
                for member, cite in members[:MAX_ROLE_MEMBERS]:
                    controllers.append(
                        Controller(
                            role=name,
                            power="other",
                            account=self.account(member),
                            on=contract,
                            evidence=[cite],
                        )
                    )
        return done

    def _replay(
        self, contract: str
    ) -> tuple[RoleEvents | None, dict[str, list[tuple[str, Evidence]]]]:
        """Current holders of each role of ``contract``, from its events: role -> holders
        in the order they were granted, each with the grant that still stands."""
        before = self.evm.requests
        first = self.evm.deployed_at(contract)
        if first is None:
            return None, {}
        logs = self.evm.logs_between(
            contract, [[ROLE_GRANTED, ROLE_REVOKED]], first, self.evm.block
        )
        held: dict[str, dict[str, Evidence]] = {}
        for log in logs:
            topics = log.get("topics")
            if not isinstance(topics, list) or len(topics) != 4:
                continue
            role, member = str(topics[1]).lower(), "0x" + str(topics[2])[-40:].lower()
            if topics[0] == ROLE_GRANTED:
                held.setdefault(role, {})[member] = Evidence(
                    kind="derived",
                    address=contract,
                    call="RoleGranted(bytes32,address,address)",
                    args=[role, member, f"block {int(str(log.get('blockNumber')), 16)}"],
                    raw=str(log.get("transactionHash")),
                )
            else:
                held.get(role, {}).pop(member, None)
        read = RoleEvents(
            contract=contract,
            from_block=first,
            events=len(logs),
            requests=self.evm.requests - before,
        )
        return read, {role: list(members.items()) for role, members in held.items() if members}

    def _can_mint(self, token: str, holder: str) -> tuple[Read, Read]:
        """Simulate ``mint(holder, 1)`` as ``holder`` and as an address with no role. The
        holder can mint when the first does not revert and the second does."""
        args = [holder, 1]
        return (
            self.evm.simulate(holder, token, "mint(address,uint256)", args),
            self.evm.simulate(NOBODY, token, "mint(address,uint256)", args),
        )

    def account(self, address: str, depth: int = 0, seen: tuple[str, ...] = ()) -> Account:
        """Classify ``address``. Each account is read once per document."""
        address = address.lower()
        if depth == 0 and address in self._accounts:
            return self._accounts[address]
        account = self._classify(address, depth, seen)
        if depth == 0:
            self._accounts[address] = account
        return account

    def _classify(self, address: str, depth: int, seen: tuple[str, ...]) -> Account:
        if address == ZERO:
            return Account(address=address, kind="zero", note="the zero address: nobody holds it")
        code = self.evm.code(address)
        digest = "0x" + keccak256(code).hex() if code else None
        cites = [
            evidence(
                Read(
                    address,
                    "eth_getCode",
                    (),
                    None,
                    (digest,) if digest else None,
                    None if digest else "no code: not a contract",
                )
            )
        ]
        if not code:
            return Account(address=address, kind="eoa", evidence=cites)
        if code[:3] == EIP7702_PREFIX and len(code) == 23:
            note = f"an EIP-7702 account delegating to 0x{code[3:].hex()}"
            return Account(address=address, kind="eoa_delegated", note=note, evidence=cites)

        call = self.evm.call
        threshold = call(address, "getThreshold()", ["uint256"])
        owners = call(address, "getOwners()", ["address[]"])
        if threshold.values and owners.values:
            version = call(address, "VERSION()", ["string"])
            modules = call(
                address,
                "getModulesPaginated(address,uint256)",
                ["address[]", "address"],
                [SAFE_SENTINEL, SAFE_MODULE_PAGE],
            )
            listed = list(modules.values[0]) if modules.values else None  # type: ignore[call-overload]
            return Account(
                address=address,
                kind="safe",
                threshold=int(str(threshold.values[0])),
                owners=list(owners.values[0]),  # type: ignore[call-overload]
                modules=listed,
                modules_complete=(
                    modules.values[1] in (SAFE_SENTINEL, ZERO) if modules.values else None
                ),
                version=str(version.values[0]) if version.values else None,
                note=None if modules.values else "getModulesPaginated() did not answer",
                evidence=cites + [evidence(r) for r in (threshold, owners, version, modules)],
            )
        delay = call(address, "getMinDelay()", ["uint256"])
        cites += [evidence(threshold), evidence(owners), evidence(delay)]
        if not delay.values:
            delay = call(address, "delay()", ["uint256"])
            cites.append(evidence(delay))
        if delay.values:
            return Account(
                address=address,
                kind="timelock",
                delay_seconds=int(str(delay.values[0])),
                note="who may propose and execute on the timelock is not read",
                evidence=cites,
            )
        owner = call(address, "owner()", ["address"])
        cites.append(evidence(owner))
        parent: Account | None = None
        why: str | None = "not a Safe or a timelock, and owner() did not answer"
        if owner.values:
            holder = str(owner.values[0])
            if holder in (*seen, address):
                why = f"owner() leads back to {holder}: a cycle"
            elif depth >= MAX_DEPTH:
                why = f"owner() is {holder}; not followed past {MAX_DEPTH} contracts"
            else:
                parent, why = self.account(holder, depth + 1, (*seen, address)), None
        return Account(
            address=address, kind="contract", controlled_by=parent, note=why, evidence=cites
        )
