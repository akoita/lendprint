# Control: who can change it?

For someone deciding whether a market's collateral can be changed, created or frozen by
one party. The desk reads who holds each power over the collateral token, what the token
converts into, and how its supply just moved.

```bash
export RISKDESK_RPC_URL_1=<Ethereum RPC URL>
uv run riskdesk market <market-id> --chain-id 1 > market.json
uv run riskdesk token-control --chain-id 1 --market market.json --out controls/
uv run riskdesk token-backing --chain-id 1 --market market.json --out backings/
uv run riskdesk token-supply  --chain-id 1 --market market.json --out supplies/
uv run riskdesk check-control --controls controls/ market.json       # offline
uv run riskdesk check-backing --backings backings/ market.json       # offline
uv run riskdesk check-supply --supplies supplies/ --controls controls/ --backings backings/ market.json
```

Each `check-*` command prints its findings and exits 1 on a finding of medium severity
or worse. A report built with `riskdesk report` holds the same findings under the
question `control`: see [published reports](published-reports.md).

## How the answer is built

```mermaid
flowchart LR
    token[Collateral token] --> roles[Control document:<br/>proxy admin, owner, minter,<br/>pauser, each followed to its end]
    token --> layers[Backing document:<br/>what each layer converts into,<br/>bridges it names]
    token --> moves[Supply document:<br/>mints and burns, last 24 hours]
    roles --> c1[Control check]
    layers --> c2[Backing check]
    moves --> c3[Supply check]
    roles --> c3
    layers --> c3
    c1 --> findings[Findings under control]
    c2 --> findings
    c3 --> findings
```

| Check | It asks | Worst findings | Rules |
|---|---|---|---|
| Collateral control | Where does each power over the token end: a Safe, a timelock, or one key? | One key that the chain shows is single can upgrade the token or holds an admin or mint role (high) | [Control rules](control-rules.md) |
| Collateral backing | What does the token convert into, and does a layer loop, depend on a bridge, or sit in this market? | A chain that loops, a layer that lends in this same market (high) | [Backing rules](backing-rules.md) |
| Collateral supply | Did supply just move a lot, and is a mint role bounded by anything on chain? | One mint of 5% or more of supply with nothing below the token (medium) | [Supply rules](supply-rules.md) |

A control path is followed until it reaches a timelock, a Safe or an address with no
code. An address with no code is reported at medium severity, not high: it may be one
private key or a custody wallet, and the chain does not show which.

## What this cannot see

- **Who holds a key.** Custody and MPC arrangements are invisible on chain. A Safe's
  signers are listed, not identified, and the desk cannot tell that two signers are one
  person.
- **Roles behind an interface it does not read.** Without `--role-events` only known
  getters are read. With it, roles kept outside OpenZeppelin `AccessControl` events are
  still missed. The control document lists every getter that did not answer.
- **Who may act through a timelock.** A timelock ends the path, so a single proposer
  behind it is not reported.
- **Upgrade rights outside the standard slots.** Beacons, diamonds, custom slots and
  the UUPS upgrade right in an implementation are not read.
- **The loan token, and a wrapper's underlying token.** Only the collateral token itself
  is read for control.
- **Reserves held off chain.** A custodian's bitcoin or a bank account is not seen: such
  a token is one layer ending the walk. Nothing checks that a layer holds what it
  reports, and proof-of-reserve feeds are not read.
- **A bridge the token does not name.** An escrow contract that simply holds the token
  is not found. rsETH is the known case, counted as missed on the
  [backtest scoreboard](backtest-scoreboard.md).
- **Mints that emit no transfer from the zero address.** A rebasing token, or one with
  its own issue event, shows no mint while its supply moves. The window is 24 hours.
- **Protocol governance.** Morpho's own roles and a vault curator's rights are in the
  market and vault documents, but no rule in these three checks judges them.

The full lists are in the Limits sections of the three rule pages.
