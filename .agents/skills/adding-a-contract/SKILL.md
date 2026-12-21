---
name: adding-a-contract
description: |
  Add a new Solidity contract: where it lives, Foundry wiring, tests, and the ABI export
  that other programs read. Use when creating or restructuring a contract under contracts/.
  Do NOT use for reviewing security (contract-security-review) or deploying (deploying-contracts).
version: 1.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---

# Add / Modify Contract

Follow these steps when adding or modifying a Solidity smart contract.

## 1. Decide the module

There is one Foundry project, `contracts/cross-chain/` (the name predates the decision to take cross-chain out of the core). Pick the
folder under its `src/`:

| Folder | Purpose |
|---|---|
| `src/lending/` | The lending market, its rate model and maths |
| `src/lending/oracles/` | Price sources behind `IOracle` |
| `src/examples/` | Self-contained examples, not part of the core |

## 2. Write the contract

- Place source files in `contracts/cross-chain/src/<folder>/`
- Use Solidity 0.8.x
- Import from OpenZeppelin via `@openzeppelin/contracts-upgradeable/`
- Use `forge-std` for test utilities

### Naming conventions

- Contracts: `PascalCase.sol`
- Interfaces: `I<ContractName>.sol` beside the contracts that use them
- Libraries: `<Purpose>.sol` beside their users (see `SharesMath.sol`)

## 3. Write tests

- Place tests in `contracts/cross-chain/test/<folder>/`
- Name test files `<ContractName>.t.sol`
- Use Foundry test patterns:

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Test.sol";
import "../src/MyContract.sol";

contract MyContractTest is Test {
    MyContract myContract;

    function setUp() public {
        myContract = new MyContract();
    }

    function test_BasicFunctionality() public {
        // Arrange, Act, Assert
    }

    function testFuzz_WithRandomInput(uint256 amount) public {
        vm.assume(amount > 0 && amount < type(uint128).max);
        // ...
    }
}
```

## 4. Build and test

// turbo
```bash
cd contracts/cross-chain && forge build --sizes
```

// turbo
```bash
cd contracts/cross-chain && forge test --gas-report -vvv
```

## 5. Format check

// turbo
```bash
cd contracts/cross-chain && forge fmt
```

## 6. Security scan (optional, runs in CI)

```bash
uv sync --locked --group slither   # Slither is locked in the root uv.lock
cd contracts/cross-chain && uv run --locked --no-sync slither .   # scope and fail level in slither.config.json
```

## 7. Deployment script

If the contract needs deployment, add a Foundry script in `contracts/cross-chain/script/`
(`DeployLendingMarketLocal.s.sol` is the reference: Anvil only, writes addresses to JSON):

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Script.sol";
import "../src/MyContract.sol";

contract DeployMyContract is Script {
    function run() public {
        uint256 deployerPrivateKey = vm.envUint("PRIVATE_KEY");
        vm.startBroadcast(deployerPrivateKey);
        new MyContract();
        vm.stopBroadcast();
    }
}
```

## 8. Local deploy test

```bash
# Start local Anvil
anvil &

# Run deployment
cd contracts/cross-chain && forge script script/DeployMyContract.s.sol --rpc-url http://localhost:8545 --broadcast
```

## Critical reminders

- **Do not commit** `broadcast/` or `out/` directories — they are in `.gitignore`
- **Do not lower** fuzz run counts below the CI profile values (`fuzz.runs = 64`)
- **Always run** `forge fmt` before committing Solidity changes
