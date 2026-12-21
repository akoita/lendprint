# Contracts

For an engineer building, testing or reading the Solidity. There is one Foundry project,
`cross-chain/` (the name predates the decision to take cross-chain out of the core).

| Path | What it holds |
|---|---|
| `cross-chain/src/lending/` | The isolated lending market, its rate model, share maths and oracle wrapper |
| `cross-chain/src/examples/ccip/` | A small CCIP message-verification example, not part of the core |
| `cross-chain/test/` | Unit, fuzz and invariant tests for both |
| `cross-chain/script/DeployLendingMarketLocal.s.sol` | Local Anvil deploy; writes `deployments/lending-<chainId>.json` |
| `abi/LendingMarket.json` | Canonical ABI; `scripts/checks/check_abi_export.py` fails when it differs from the build |
| `lib/` | `forge-std` and OpenZeppelin, as git submodules |

```bash
git submodule update --init --recursive
cd contracts/cross-chain
forge build
forge test
```

The original vault, bridges, protocol adapters, escrow, identity and governance contracts
were removed and are readable on the `v0-breadth-archive` branch. Why: the
[self-audit](../docs/02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md).

Design: [LENDING_CORE.md](../docs/02_Architecture/architecture/LENDING_CORE.md).
Testing conventions: the `contract-testing` skill.
