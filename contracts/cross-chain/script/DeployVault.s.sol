// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import "forge-std/Script.sol";
import {CrossChainVault} from "../src/CrossChainVault.sol";
import {InterestRateModel} from "../src/InterestRateModel.sol";
import {MultiTokenPriceOracle} from "../src/oracles/MultiTokenPriceOracle.sol";

/**
 * @title DeployVault
 * @notice Deployment script for CrossChainVault with all features
 *
 * Features deployed:
 * - Variable/Stable interest rates
 * - Reserve factor (10%)
 * - Emergency pause mechanism (24h timelock)
 * - Flash loans (0.09% fee)
 *
 * Usage:
 *   # Sepolia
 *   forge script script/DeployVaultV30.s.sol:DeployVaultV30 --rpc-url sepolia --broadcast
 *
 *   # Amoy
 *   forge script script/DeployVaultV30.s.sol:DeployVaultV30 --rpc-url amoy --broadcast
 */
contract DeployVault is Script {
    // ========== NETWORK CONFIGURATION ==========

    // Axelar Gateway addresses
    address constant SEPOLIA_GATEWAY = 0xe432150cce91c13a887f7D836923d5597adD8E31;
    address constant AMOY_GATEWAY = 0xe432150cce91c13a887f7D836923d5597adD8E31;

    // Axelar Gas Service addresses
    address constant SEPOLIA_GAS_SERVICE = 0xbE406F0189A0B4cf3A05C286473D23791Dd44Cc6;
    address constant AMOY_GAS_SERVICE = 0xbE406F0189A0B4cf3A05C286473D23791Dd44Cc6;

    // Chainlink Price Feeds - Sepolia
    address constant SEPOLIA_ETH_USD = 0x694AA1769357215DE4FAC081bf1f309aDC325306;
    address constant SEPOLIA_USDC_USD = 0xA2F78ab2355fe2f984D808B5CeE7FD0A93D5270E;
    address constant SEPOLIA_DAI_USD = 0x14866185B1962B63C3Ea9E03Bc1da838bab34C19;
    address constant SEPOLIA_LINK_USD = 0xc59E3633BAAC79493d908e63626716e204A45EdF;

    // Chainlink Price Feeds - Amoy
    address constant AMOY_MATIC_USD = 0x001382149eBa3441043c1c66972b4772963f5D43;
    address constant AMOY_USDC_USD = 0x1b8739bB4CdF0089d07097A9Ae5Bd274b29C6F16;

    // Token addresses - Sepolia (common test tokens)
    address constant SEPOLIA_USDC = 0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238;
    address constant SEPOLIA_DAI = 0xFF34B3d4Aee8ddCd6F9AFFFB6Fe49bD371b8a357; // Aave DAI on Sepolia
    address constant SEPOLIA_LINK = 0x779877A7B0D9E8603169DdbD7836e478b4624789;

    // ── Base Sepolia (#47 flagship chain B). Verified against the official
    //    Chainlink data-feed directory + Axelar testnet config on 2026-07-16.
    //    RE-VERIFY before broadcasting, per the DeployBridgeV2 convention.
    address constant BASE_GATEWAY = 0xe432150cce91c13a887f7D836923d5597adD8E31;
    address constant BASE_GAS_SERVICE = 0xbE406F0189A0B4cf3A05C286473D23791Dd44Cc6;
    address constant BASE_ETH_USD = 0x4aDC67696bA383F43DD60A9e78F2C97Fbbfc7cb1;
    address constant BASE_USDC_USD = 0xd30e2101a97dcbAeBCBC04F14C3f624E67A35165;
    address constant BASE_LINK_USD = 0xb113F5A928BCfF189C998ab20d753a47F9dE5A61;
    address constant BASE_USDC = 0x036CbD53842c5426634e7929541eC2318f3dCF7e; // Circle testnet USDC
    address constant BASE_LINK = 0xE4aB69C077896252FAFBD49EFD26B5D171A32410; // CCIP-registered LINK

    // Collateral factors (basis points)
    uint256 constant USDC_FACTOR = 9000; // 90%
    uint256 constant DAI_FACTOR = 8500; // 85%
    uint256 constant WETH_FACTOR = 8500; // 85%
    uint256 constant LINK_FACTOR = 7500; // 75%

    function run() external {
        uint256 deployerPrivateKey = vm.envUint("PRIVATE_KEY");
        uint256 chainId = block.chainid;

        vm.startBroadcast(deployerPrivateKey);

        // Deploy based on network
        if (chainId == 11155111) {
            // Sepolia
            deploySepolia();
        } else if (chainId == 84532) {
            // Base Sepolia (#47)
            deployBaseSepolia();
        } else if (chainId == 80002) {
            // Amoy
            deployAmoy();
        } else {
            revert("Unsupported network");
        }

        vm.stopBroadcast();
    }

    function deploySepolia() internal {
        console.log("Deploying to Sepolia...");
        console.log("Deployer:", msg.sender);

        // 1. Deploy Interest Rate Model
        console.log("\n1. Deploying InterestRateModel...");
        InterestRateModel rateModel = new InterestRateModel();
        console.log("   InterestRateModel:", address(rateModel));

        // 2. Deploy Price Oracle
        console.log("\n2. Deploying MultiTokenPriceOracle...");
        MultiTokenPriceOracle oracle = new MultiTokenPriceOracle(SEPOLIA_ETH_USD);
        console.log("   MultiTokenPriceOracle:", address(oracle));

        // Configure price feeds
        console.log("\n3. Configuring price feeds...");
        oracle.addTokenPriceFeed(SEPOLIA_USDC, SEPOLIA_USDC_USD, 6);
        console.log("   USDC feed configured");
        oracle.addTokenPriceFeed(SEPOLIA_LINK, SEPOLIA_LINK_USD, 18);
        console.log("   LINK feed configured");

        // 3. Deploy Vault
        console.log("\n4. Deploying CrossChainVault...");
        CrossChainVault vault =
            new CrossChainVault(SEPOLIA_GATEWAY, SEPOLIA_GAS_SERVICE, address(oracle), address(rateModel));
        console.log("   CrossChainVault:", address(vault));

        // 4. Add supported tokens to vault
        console.log("\n5. Adding supported tokens...");
        vault.addToken(SEPOLIA_USDC, USDC_FACTOR);
        console.log("   USDC added (90% collateral factor)");
        vault.addToken(SEPOLIA_LINK, LINK_FACTOR);
        console.log("   LINK added (75% collateral factor)");

        // Summary
        console.log("\n========== DEPLOYMENT SUMMARY (Sepolia) ==========");
        console.log("InterestRateModel:    ", address(rateModel));
        console.log("MultiTokenPriceOracle:", address(oracle));
        console.log("CrossChainVault:      ", address(vault));
        console.log("");
        console.log("Features enabled:");
        console.log("  - Variable/Stable interest rates");
        console.log("  - Reserve factor: 10%");
        console.log("  - Flash loan fee: 0.09%");
        console.log("  - Emergency pause: 24h timelock");
        console.log("==================================================");
    }

    function deployBaseSepolia() internal {
        console.log("Deploying to Base Sepolia...");
        console.log("Deployer:", msg.sender);

        InterestRateModel rateModel = new InterestRateModel();
        console.log("   InterestRateModel:", address(rateModel));

        MultiTokenPriceOracle oracle = new MultiTokenPriceOracle(BASE_ETH_USD);
        console.log("   MultiTokenPriceOracle:", address(oracle));

        oracle.addTokenPriceFeed(BASE_USDC, BASE_USDC_USD, 6);
        oracle.addTokenPriceFeed(BASE_LINK, BASE_LINK_USD, 18);
        console.log("   Price feeds configured (USDC, LINK)");

        CrossChainVault vault = new CrossChainVault(BASE_GATEWAY, BASE_GAS_SERVICE, address(oracle), address(rateModel));
        console.log("   CrossChainVault:", address(vault));

        vault.addToken(BASE_USDC, USDC_FACTOR);
        vault.addToken(BASE_LINK, LINK_FACTOR);

        console.log("\n========== DEPLOYMENT SUMMARY (Base Sepolia) ==========");
        console.log("InterestRateModel:    ", address(rateModel));
        console.log("MultiTokenPriceOracle:", address(oracle));
        console.log("CrossChainVault:      ", address(vault));
        console.log("=======================================================");
    }

    function deployAmoy() internal {
        console.log("Deploying to Amoy (Polygon)...");
        console.log("Deployer:", msg.sender);

        // 1. Deploy Interest Rate Model
        console.log("\n1. Deploying InterestRateModel...");
        InterestRateModel rateModel = new InterestRateModel();
        console.log("   InterestRateModel:", address(rateModel));

        // 2. Deploy Price Oracle
        console.log("\n2. Deploying MultiTokenPriceOracle...");
        MultiTokenPriceOracle oracle = new MultiTokenPriceOracle(AMOY_MATIC_USD);
        console.log("   MultiTokenPriceOracle:", address(oracle));

        // Configure price feeds
        console.log("\n3. Configuring price feeds...");
        // Note: Add actual Amoy token addresses when deploying
        // oracle.addTokenPriceFeed(AMOY_USDC, AMOY_USDC_USD, 6);

        // 3. Deploy Vault
        console.log("\n4. Deploying CrossChainVault...");
        CrossChainVault vault = new CrossChainVault(AMOY_GATEWAY, AMOY_GAS_SERVICE, address(oracle), address(rateModel));
        console.log("   CrossChainVault:", address(vault));

        // Summary
        console.log("\n========== DEPLOYMENT SUMMARY (Amoy) ==========");
        console.log("InterestRateModel:    ", address(rateModel));
        console.log("MultiTokenPriceOracle:", address(oracle));
        console.log("CrossChainVault:      ", address(vault));
        console.log("");
        console.log("Features enabled:");
        console.log("  - Variable/Stable interest rates");
        console.log("  - Reserve factor: 10%");
        console.log("  - Flash loan fee: 0.09%");
        console.log("  - Emergency pause: 24h timelock");
        console.log("================================================");
    }
}
