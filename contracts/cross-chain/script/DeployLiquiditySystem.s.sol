// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import "forge-std/Script.sol";
import "../src/LiquidityRouter.sol";
import "../src/adapters/LocalVaultAdapter.sol";
import "../src/adapters/MessageBridgeLiquidityAdapter.sol";
import "../src/adapters/AaveV3Adapter.sol";
import "../src/adapters/CompoundV3Adapter.sol";
import "../src/adapters/MorphoAdapter.sol";
import "../src/interfaces/ILiquiditySource.sol";
import "../src/CrossChainVault.sol";

/**
 * @title DeployLiquiditySystem
 * @notice Deployment script for the Cross-Chain Liquidity system
 *
 * Usage:
 *   forge script script/DeployLiquiditySystem.s.sol --rpc-url $ETH_RPC_URL --broadcast --verify
 */
contract DeployLiquiditySystem is Script {
    // Mainnet Addresses (Ethereum)
    address constant AAVE_POOL = 0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2;
    address constant AAVE_DATA_PROVIDER = 0x7B4EB56E7CD4b454BA8ff71E4518426369a138a3;
    address constant COMPOUND_USDC_COMET = 0xc3d688B66703497DAA19211EEdff47f25384cdc3;
    address constant MORPHO = 0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb;

    // Tokens
    address constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;
    address constant USDC = 0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48;

    // Aave aTokens (Mainnet)
    address constant A_WETH = 0x4d5F47FA6A74757f35C14fD3a6Ef8E3C9BC514E8;
    address constant A_USDC = 0x98C23E9d8f34FEFb1B7BD6a91B7FF122F4e16F5c;

    // Bridge Config (Mainnet)
    address constant MESSAGE_BRIDGE = 0x0000000000000000000000000000000000000000; // Replace with real bridge address

    function run() external {
        uint256 deployerPrivateKey = vm.envUint("PRIVATE_KEY");
        address deployer = vm.addr(deployerPrivateKey);

        console.log("Starting Liquidity System Deployment...");
        console.log("Deployer:", deployer);

        vm.startBroadcast(deployerPrivateKey);

        // 1. Deploy LiquidityRouter
        address localVault = vm.envAddress("LOCAL_VAULT_ADDRESS");
        LiquidityRouter router = new LiquidityRouter(localVault);
        console.log("LiquidityRouter deployed at:", address(router));

        // 2. Deploy LocalVaultAdapter
        // Assumes Local Vault is already deployed (need to pass its address)
        LocalVaultAdapter localAdapter = new LocalVaultAdapter(localVault);
        router.registerLiquiditySource(ILiquiditySource.SourceType.LOCAL_VAULT, address(localAdapter));
        console.log("LocalVaultAdapter registered at:", address(localAdapter));

        // Authorize LocalVaultAdapter in the vault
        CrossChainVault(payable(localVault)).setAdapterAuthorization(address(localAdapter), true);
        console.log("LocalVaultAdapter authorized in Vault");

        // 3. Deploy External Protocol Adapters (Mainnet only)
        bool isLocal = block.chainid == 31337 || block.chainid == 31338 || block.chainid == 31339;

        if (!isLocal) {
            // Aave V3
            AaveV3Adapter aaveAdapter = new AaveV3Adapter(AAVE_POOL, AAVE_DATA_PROVIDER, WETH);
            aaveAdapter.addSupportedToken(WETH, A_WETH);
            aaveAdapter.addSupportedToken(USDC, A_USDC);
            router.registerLiquiditySource(ILiquiditySource.SourceType.EXTERNAL_AAVE, address(aaveAdapter));
            console.log("AaveV3Adapter registered at:", address(aaveAdapter));

            // Compound V3
            CompoundV3Adapter compoundAdapter = new CompoundV3Adapter(WETH);
            compoundAdapter.addComet(COMPOUND_USDC_COMET);
            router.registerLiquiditySource(ILiquiditySource.SourceType.EXTERNAL_COMPOUND, address(compoundAdapter));
            console.log("CompoundV3Adapter registered at:", address(compoundAdapter));

            // Morpho
            MorphoAdapter morphoAdapter = new MorphoAdapter(MORPHO, WETH);
            router.registerLiquiditySource(ILiquiditySource.SourceType.EXTERNAL_MORPHO, address(morphoAdapter));
            console.log("MorphoAdapter registered at:", address(morphoAdapter));
        } else {
            console.log("Skipping external protocol adapters on local network");
        }

        // 4. Deploy MessageBridge Adapter (Optional/Testnet)
        if (MESSAGE_BRIDGE != address(0)) {
            MessageBridgeLiquidityAdapter msgBridgeAdapter = new MessageBridgeLiquidityAdapter(MESSAGE_BRIDGE);
            // Register as both a source and a bridge adapter for the current chain
            router.registerLiquiditySource(ILiquiditySource.SourceType.CROSS_CHAIN_BRIDGE, address(msgBridgeAdapter));
            // Also register as bridge adapter for local chains (31337-31339)
            router.registerBridgeAdapter(31337, address(msgBridgeAdapter));
            router.registerBridgeAdapter(31338, address(msgBridgeAdapter));
            router.registerBridgeAdapter(31339, address(msgBridgeAdapter));

            console.log("MessageBridgeLiquidityAdapter registered at:", address(msgBridgeAdapter));
        }

        vm.stopBroadcast();

        console.log("\n=== Deployment Complete ===");
        console.log("Router:", address(router));
        console.log("Local Adapter:", address(localAdapter));
    }
}
