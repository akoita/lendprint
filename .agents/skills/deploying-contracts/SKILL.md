---
name: deploying-contracts
description: |
  Deploy contracts to a local Anvil chain (or, with the owner's approval, a public testnet)
  and read the resulting addresses from contracts/deployments/. Use when deploying or
  re-deploying contracts.
  NOTE: no cloud environment exists (cost posture); mainnet is out of scope until the
  security audit. Do NOT use for cloud infrastructure — that lives in fusion-prime-iac.
version: 1.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---

# Deploy Contracts

Follow these steps to deploy or update smart contracts across environments.

## Local Deployment (Anvil)

### Lending market

```bash
anvil &
cd contracts/cross-chain
forge script script/DeployLendingMarketLocal.s.sol --rpc-url http://localhost:8545 \
  --broadcast --private-key 0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80
```

It deploys test WETH and USDC, hand-set feeds (flagged `// MOCK:`), the oracle, the rate model
and one market, then writes `lending-<chainId>.json` in `contracts/deployments/` (contract name to
address). Read addresses from that file; never hardcode them. The key is Anvil's public
default account 0.

Or run `make local-deploy-contracts`, which does the same against `http://localhost:8545`.

## Single Contract Deployment (Foundry script)

### 1. Write deployment script

Place in `contracts/<module>/script/Deploy<Contract>.s.sol`:

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "forge-std/Script.sol";
import "../src/MyContract.sol";

contract DeployMyContract is Script {
    function run() public {
        uint256 deployerPrivateKey = vm.envUint("PRIVATE_KEY");
        vm.startBroadcast(deployerPrivateKey);

        MyContract mc = new MyContract();
        console.log("Deployed MyContract at:", address(mc));

        vm.stopBroadcast();
    }
}
```

### 2. Deploy locally

```bash
cd contracts/cross-chain
forge script script/DeployMyContract.s.sol \
  --rpc-url http://localhost:8545 \
  --broadcast \
  -vvv
```

### 3. Deploy to testnet (Sepolia)

```bash
cd contracts/cross-chain
forge script script/DeployMyContract.s.sol \
  --rpc-url $SEPOLIA_RPC_URL \
  --private-key $PRIVATE_KEY \
  --broadcast \
  --verify \
  --etherscan-api-key $ETHERSCAN_API_KEY \
  -vvv
```

## Testnet and mainnet

No workflow deploys to a public network: the vault-era `contracts-deploy.yml` was removed
with the old contracts. A testnet broadcast needs the owner's approval (AGENTS.md);
mainnet is out of scope until an external audit.

## Post-deployment

1. Save the deployed contract addresses to `contracts/deployments/<network>.json`
2. Point the risk desk at the new addresses (`RISKDESK_RPC_URL` and the deployment file)
3. Run a smoke test against the deployed contract

## Critical reminders

- **Never commit** `broadcast/` directories
- **Never commit** real private keys — use `.env` files or GCP Secret Manager
- **Always verify** contracts on block explorers after testnet/mainnet deployment
- **Use the `production` Foundry profile** for mainnet: `FOUNDRY_PROFILE=production forge script ...`
