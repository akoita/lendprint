# Collateral control rules

For an analyst reading a control report, or a contributor changing a rule. The check
answers: who can change the token this market lends against, and is that one key?

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk token-control --chain-id 1 --market market.json --out controls/
uv run riskdesk check-control --controls controls/ market.json   # exit 1 on medium or worse
```

`token-control` is the only step that reads the chain. It reads each token once and skips
a token already in `controls/`; pass `--refresh` to read it again. Pass `--role-events` to
also find roles that have no getter: see [role events](#role-events). `check-control` is
pure: it reads the market document and the cached control document, with no network. The
code is `src/riskdesk/checks/control.py`, and each rule's fixtures are in
`tests/unit/test_control_check.py`.

## How it works

```mermaid
flowchart LR
    token[Collateral token on chain] -->|token-control, once| cache[Control document per token]
    market[Market document] --> check[check-control, offline]
    cache --> check
    check --> S[each power and where its path ends]
    check --> F[findings]
    check --> U[unevaluated]
```

`token-control` pins one block and answers three questions.

1. **Is the token a proxy, and who can change its code?** It reads the EIP-1967 and
   ZeppelinOS implementation and admin slots.
2. **Which roles does it expose, and who holds each?** It calls the getters in the table
   below and lists up to 10 members of an enumerable `DEFAULT_ADMIN_ROLE`.
3. **What kind of account is each holder?** See the account kinds below.

| Getter | Role | Power |
|---|---|---|
| admin slot of the proxy | `proxy_admin` | upgrade |
| `owner()`, `defaultAdmin()`, `authority()`, `getRoleMember(0x00, i)` | `owner`, `default_admin`, `authority`, `default_admin_role_member` | admin |
| `masterMinter()`, `minter()`, `supplyController()` | `master_minter`, `minter`, `supply_controller` | mint |
| `pauser()`, `blacklister()` | `pauser`, `blacklister` | freeze |
| `rescuer()` | `rescuer` | other |

| Account kind | Recognised by | Recorded |
|---|---|---|
| `zero` | The zero address | Nobody holds the role |
| `eoa` | No code at the address | Nothing more: the chain shows no signing policy |
| `eoa_delegated` | Code is an EIP-7702 delegation (`0xef0100` and an address) | The delegate |
| `safe` | `getThreshold()` and `getOwners()` answer | Threshold, signers, version, enabled modules |
| `timelock` | `getMinDelay()` or `delay()` answers | The delay in seconds |
| `contract` | Anything else with code | Its `owner()`, followed up to 3 contracts deep; a cycle stops the walk |

### Role events

Many tokens keep their roles in OpenZeppelin `AccessControl` without a getter per role and
without enumeration. `token-control --role-events` finds them from the token's own events.

```mermaid
flowchart LR
    first[First block with code,<br/>by bisection] --> logs[RoleGranted and RoleRevoked<br/>up to the pinned block]
    logs --> holders[Holders of each role now]
    holders --> test{Can the holder mint?}
    test -->|a contract that can| again[The same read on that contract]
    test -->|otherwise| listed[Listed with power 'other']
    again --> behind[Holders of its roles, marked 'on' it]
```

- **Power.** `DEFAULT_ADMIN_ROLE` is admin, `MINTER_ROLE` is mint and `PAUSER_ROLE` is
  freeze. For any other role the reader simulates `mint(holder, 1)` as the holder and as an
  address with no role. The holder can mint when only the first succeeds.
- **One contract deep.** A contract that can mint has its own role events read. Its role
  holders are listed with `on` set to that contract and power `other`: what a role allows
  on that contract is not read.
- **Cost.** One `eth_getLogs` request per 10,000 blocks since the contract's first block,
  plus about 25 requests to find that block. The node must serve old state and old logs.
  The control document's `role_events` lists each contract read and its request count.

Measured on 2026-12-20 on a metered archive endpoint that serves about one log request a
second:

| Token, block | Contracts read | Requests | Time |
|---|---|---|---|
| USR, 24,659,163 | The token and 5 contracts that can mint it | 1,863 | 57 minutes |
| ftUSD, 26,669,171 | The token and its minter contract | 516 | not timed |

At that cost the read is not a default, and a survey of every listed token was not run.

A **control path** is a holder followed by each account that controls it, for example a
ProxyAdmin contract and the Safe that owns it. The rules look at the last account in the
path.

## Rule catalogue

Rule ids are stable: a published id never changes meaning.

| Rule | Severity | Fires when | Evaluated |
|---|---|---|---|
| `control.single_key_upgrade` | high | The token is a proxy and its admin's path ends at a key the chain shows is single | Needs a proxy with an admin in its admin slot |
| `control.single_key_role` | high | An admin or mint role's path ends at a key the chain shows is single. One finding per key, naming its roles | Needs at least one role found, and a complete admin list |
| `control.unshown_signer_upgrade` | medium | The token is a proxy and its admin's path ends at an address with no code | Needs a proxy with an admin in its admin slot |
| `control.unshown_signer_role` | medium | An admin or mint role's path ends at an address with no code. One finding per address, naming its roles | Needs at least one role found, and a complete admin list |
| `control.single_key_on_mint_contract` | medium | A single key, or an address with no code, holds a role on a contract that can mint the token. One finding per key | Needs the role events (`--role-events`) |
| `control.single_key_freeze` | medium | A pauser or blacklister role's path ends at a single key or an address with no code. One finding per key | Needs at least one role found |
| `control.upgrade_without_delay` | low | The token is a proxy and no timelock with a delay of 1 second or more is in the admin's path | Needs a proxy with an admin in its admin slot |
| `control.safe_module` | medium | A Safe anywhere in a control path has at least one module enabled. One finding per Safe | Needs the Safe to list its modules |
| `control.unknown_controller` | info | A control path ends at a contract that is not a Safe or a timelock and whose owner could not be followed | Always |

A **key the chain shows is single** is an EIP-7702 delegated account or a Safe whose
threshold is 1. An **address with no code** is one private key, or a custody or MPC wallet
with its own signing policy. The chain does not show which, so the finding is medium and
says so. Since check version 1.1.0 these are separate rules; before, both were high.

Thresholds are in `Limits` in the code. Each finding names the path, the block the
control document was read at, and JSON Pointers into the documents. Pointers that start
with `/control` point into the token's control document; the others point into the market
document. Without a control document for the market's collateral token on the same
chain, every rule is unevaluated.

The report also lists every power found: the role, the holder, the path, and the kind,
threshold, signer count and delay at its end, and the contract a role is held `on` when
that is not the token.

## Fixtures

Each rule has one true positive and one true negative. Control documents were recorded on
2026-12-20 at Ethereum block 26,669,171, with every RPC answer
(`tests/snapshots/tokens/`). FXRP, EIGEN and ftUSD have no recorded market: their
documents are served as the collateral of the recorded wstETH market.

| Rule | True positive | True negative |
|---|---|---|
| `control.single_key_upgrade` | EIGEN: the admin's path ends at a 1-of-2 Safe | kBTC: it ends at an address with no code |
| `control.single_key_role` | EIGEN: a role's path ends at a 1-of-2 Safe | cbBTC: every role is at an address with no code |
| `control.unshown_signer_upgrade` | kBTC: ProxyAdmin owned by one address with no code | EIGEN: a 1-of-2 Safe |
| `control.unshown_signer_role` | cbBTC: owner and master minter are addresses with no code | PAXG: owner is a 24-hour timelock |
| `control.single_key_on_mint_contract` | USR at block 24,659,163: one address with no code holds a role on 4 of the 5 contracts that can mint it | ftUSD, read with its role events: its minter contract has no role holder |
| `control.single_key_freeze` | cbBTC: pauser and blacklister are addresses with no code | ftUSD: both held by a 3-of-5 Safe |
| `control.upgrade_without_delay` | FXRP: a Safe upgrades directly | PAXG: the proxy admin is a 24-hour timelock |
| `control.safe_module` | ftUSD: the controlling Safe has one module enabled | FXRP: the Safe has none |
| `control.unknown_controller` | WBTC: the owner's path ends at a contract with no `owner()` | kBTC |

The USR document is pinned a week before the March 2026 mint that the
[backtest scoreboard](backtest-scoreboard.md) lists. Both role-event documents are
`*.roles.json`, recorded with `record_tokens --roles-only` and
`RISKDESK_ARCHIVE_RPC_URL_1`.

Other recorded cases: FXRP (a 6-of-11 Safe is not a single key), wstETH (no proxy and
no role found: the role rules are unevaluated), and USPC (a proxy with an empty admin
slot: the upgrade rules are unevaluated).

To re-record the documents, or rewrite them from their recordings after a schema change:

```bash
RISKDESK_RPC_URL_1=<Ethereum RPC URL> uv run python -m tests.snapshots.record_tokens
uv run python -m tests.snapshots.record_tokens --replay
```

## Results

On 2026-12-20 the reader and the check ran over the 175 collateral tokens of the markets
Morpho lists on Ethereum, at block 26,669,184, in 3,226 RPC requests.

| Result | Tokens |
|---|---|
| Proxy found (EIP-1967 or ZeppelinOS) | 83 of 175 |
| No role and no proxy admin found | 84 |
| `control.single_key_upgrade` and `control.unshown_signer_upgrade` together | 5: cbBTC, kBTC, USDC, EIGEN, wSPYx |
| `control.single_key_role` and `control.unshown_signer_role` together | 12 |
| `control.single_key_freeze` | 3 |
| `control.upgrade_without_delay` | 14 |
| `control.safe_module` | 3: ftUSD, ssftUSD, AA_FalconXUSDC |
| `control.unknown_controller` | 9 |
| Upgrade rules unevaluated (proxy with an empty admin slot) | 45 |
| Role rules unevaluated (no known getter answered) | 99 |

This survey ran with check version 1.0.0, which counted a key shown to be single and an
address with no code under one rule. The split per rule was not measured.

Read these with the limits below. cbBTC and USDC are issued by regulated custodians whose
addresses with no code are likely custody wallets; the check reports what the chain
shows. The 45 proxies with an empty admin slot are the largest blind spot: their upgrade
right is in the implementation and is not read yet.

## Limits

- Without `--role-events`, only the getters in the table are read. A token with roles
  behind another interface shows fewer controllers than it has. `not_found` in the
  control document names every getter that did not answer.
- With `--role-events`, roles kept outside OpenZeppelin `AccessControl` events (a custom
  access manager, an authority contract) are still not found.
- A role on a contract that can mint is reported, not what it allows there. The finding
  says so. Only `mint(address,uint256)` is simulated: a token that mints through another
  function shows its role holders with power `other`.
- Role events are followed one contract deep, for at most 8 minting contracts and 10
  holders per role. A document that was cut says so in `incomplete`.
- Only the collateral token is read. A wrapper's underlying token is not: in the USR
  case the wstUSR market shows nothing about USR's mint path.
- A proxy is found through the EIP-1967 and ZeppelinOS slots only. Beacons, diamonds and
  custom slots are not detected. A proxy with an empty admin slot (as in UUPS) keeps its
  upgrade right in the implementation; that right is not read.
- A timelock ends the path. Who may propose, execute and cancel on it is not read, so a
  single proposer behind a timelock is not reported.
- A Safe's signers are listed, not classified. Guards are not read. Modules are read 10
  at a time; `modules_complete: false` says the list is longer.
- An address with no code is reported as a single key. Custody and MPC arrangements are
  invisible on chain.
- What the token converts into and the bridges it names are a separate check: see
  [backing rules](backing-rules.md). Mint and burn history is in
  [supply rules](supply-rules.md). Exit liquidity is not checked.
- Only the collateral token is checked, not the loan token.
