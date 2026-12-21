# ADR: cross-chain leaves the lending core

**Status:** accepted, 2026-11-30. **Reader:** anyone deciding whether to add bridging
to the lending core, or reviewing the CCIP example.

## Decision

The lending core (`contracts/cross-chain/src/lending/`) is single-chain. It does not inherit a
bridge receiver, hold a gateway address, or accept cross-chain messages.

Cross-chain message verification survives as one small, separately tested example:
`src/examples/ccip/CreditMessenger.sol` (113 lines) with its CCIP types (40 lines). It is not
deployed and nothing in the core depends on it.

Axelar, `BridgeManager`, the bridge adapters and the old vault's inbound handlers were removed
with the old vault. They remain readable on the `v0-breadth-archive` branch.

## Why

| Finding in the original code | Consequence |
|---|---|
| The vault implemented inbound handlers only and never sent a message. | "Deposit on one chain, borrow on another" did not exist end to end. |
| The wiring script trusted the sibling vault, while messages arrive from the adapter. | No message could ever be accepted. Trusting the adapter instead would have opened the next row. |
| `BridgeManager.sendMessage` had no access control. | Anyone could make the protocol's adapter emit a forged collateral credit (`test_KnownFlaw_AnyoneCanSendBridgeMessages`). |
| The vault inherited both `AxelarExecutable` and `CCIPReceiver`. | Core accounting was coupled to two vendors' stacks. |

Making cross-chain lending correct needs an adapter, per-lane accounting of credited
collateral, rate limits and failure recovery. That is more code than the core itself, for a
feature nothing in the repository uses. A small core whose accounting can be explained on one
page is worth more than a broad one that cannot.

## What the example shows

```mermaid
sequenceDiagram
    participant L as Authorised sender (chain A)
    participant MA as CreditMessenger A
    participant R as CCIP network
    participant MB as CreditMessenger B
    L->>MA: sendCredit(chain B, account, amount)
    MA->>R: ccipSend(to peer on B)
    R->>MB: ccipReceive(message)
    MB->>MB: router? peer on source chain? new message id? rate limit? not paused?
    MB-->>MB: credited[account] += amount
```

| Check | Rejects |
|---|---|
| Caller is the CCIP router | Direct calls to `ccipReceive` |
| Source chain and sender are an allowlisted peer | Wrong sender, wrong chain |
| Message id not processed | Replay |
| Per-lane amount per hour | A flood from one compromised lane |
| Pause | Everything, during an incident |
| One authorised sender | Anyone emitting messages through the contract |

## Tests

The two-chain test:

```bash
cd contracts/cross-chain
forge test --match-contract CreditMessengerTest        # two simulated chains, every run
anvil --port 8545 --chain-id 11155111 & anvil --port 8546 --chain-id 84532 &
CCIP_FORK_A_RPC=http://127.0.0.1:8545 CCIP_FORK_B_RPC=http://127.0.0.1:8546 \
  forge test --match-contract CreditMessengerForkTest  # two real forks, as CI runs it
```

The router in the tests is a test double that records each message so the test can deliver it
on the other chain. It does not model CCIP fees, finality or the DON.

## Revisit when

A real use needs collateral on one chain to back debt on another. Then build an adapter beside
the core, with its own invariants, rather than putting bridge code back into the market.
