// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import "forge-std/Script.sol";
import "../src/CrossChainVault.sol";
import "../src/InterestRateModel.sol";
import "../src/oracles/MultiTokenPriceOracle.sol";

/**
 * @title DeployMainnet
 * @notice Deployment script for CrossChainVault to Ethereum mainnet
 *
 * IMPORTANT: Review all addresses and parameters before deployment!
 *
 * Usage:
 *   # Dry run (simulation)
 *   forge script script/DeployMainnet.s.sol --rpc-url $MAINNET_RPC_URL
 *
 *   # Live deployment (requires --broadcast and wallet)
 *   forge script script/DeployMainnet.s.sol --rpc-url $MAINNET_RPC_URL --broadcast --verify
 */
contract DeployMainnet is Script {
    // ========== MAINNET ADDRESSES ==========

    // Axelar mainnet
    address constant MAINNET_GATEWAY = 0x4F4495243837681061C4743b74B3eEdf548D56A5;
    address constant MAINNET_GAS_SERVICE = 0x2d5d7d31F671F86C782533cc367F14109a082712;

    // Chainlink price feeds - Ethereum mainnet
    address constant ETH_USD_FEED = 0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419;
    address constant USDC_USD_FEED = 0x8fFfFfd4AfB6115b954Bd326cbe7B4BA576818f6;
    address constant USDT_USD_FEED = 0x3E7d1eAB13ad0104d2750B8863b489D65364e32D;
    address constant DAI_USD_FEED = 0xAed0c38402a5d19df6E4c03F4E2DceD6e29c1ee9;
    address constant WBTC_USD_FEED = 0xF4030086522a5bEEa4988F8cA5B36dbC97BeE88c;

    // ERC20 tokens - Ethereum mainnet
    address constant USDC = 0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48;
    address constant USDT = 0xdAC17F958D2ee523a2206206994597C13D831ec7;
    address constant DAI = 0x6b175474e89094C44DA98b954EeAdeAcB5FC3aff; // DAI mainnet (placeholder)
    address constant WBTC = 0x2260FAC5E5542a773Aa44fBCfeDf7C193bc2C599;
    address constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;

    // Multi-sig (MUST UPDATE before mainnet)
    address constant MULTISIG = address(0); // TODO: Set multi-sig address

    // ========== COLLATERAL FACTORS ==========
    // Basis points (10000 = 100%)
    uint256 constant USDC_CF = 9000; // 90%
    uint256 constant USDT_CF = 8500; // 85%
    uint256 constant DAI_CF = 8500; // 85%
    uint256 constant WETH_CF = 8000; // 80%
    uint256 constant WBTC_CF = 7500; // 75%

    function run() external {
        // Safety checks
        require(MULTISIG != address(0), "Multi-sig not configured");
        require(block.chainid == 1, "Not mainnet");

        uint256 deployerPrivateKey = vm.envUint("PRIVATE_KEY");
        address deployer = vm.addr(deployerPrivateKey);

        console.log("=== MAINNET DEPLOYMENT ===");
        console.log("Deployer:", deployer);
        console.log("Multi-sig:", MULTISIG);
        console.log("Chain ID:", block.chainid);
        console.log("");

        // Confirm deployment
        console.log("!!! WARNING: This will deploy to MAINNET !!!");
        console.log("Review all parameters carefully.");
        console.log("");

        vm.startBroadcast(deployerPrivateKey);

        // 1. Deploy InterestRateModel
        InterestRateModel interestRateModel = new InterestRateModel();
        console.log("InterestRateModel:", address(interestRateModel));

        // 2. Deploy MultiTokenPriceOracle
        MultiTokenPriceOracle priceOracle = new MultiTokenPriceOracle(ETH_USD_FEED);
        console.log("MultiTokenPriceOracle:", address(priceOracle));

        // 3. Configure price feeds
        priceOracle.addTokenPriceFeed(USDC, USDC_USD_FEED, 6);
        priceOracle.addTokenPriceFeed(USDT, USDT_USD_FEED, 6);
        priceOracle.addTokenPriceFeed(DAI, DAI_USD_FEED, 18);
        priceOracle.addTokenPriceFeed(WBTC, WBTC_USD_FEED, 8);
        console.log("Price feeds configured");

        // 4. Deploy CrossChainVault
        CrossChainVault vault =
            new CrossChainVault(MAINNET_GATEWAY, MAINNET_GAS_SERVICE, address(priceOracle), address(interestRateModel));
        console.log("CrossChainVault:", address(vault));

        // 5. Configure collateral factors
        vault.addToken(USDC, USDC_CF);
        vault.addToken(USDT, USDT_CF);
        vault.addToken(DAI, DAI_CF);
        vault.addToken(WETH, WETH_CF);
        vault.addToken(WBTC, WBTC_CF);
        console.log("Collateral factors configured");

        // 6. Transfer ownership to multi-sig
        vault.transferOwnership(MULTISIG);
        priceOracle.transferOwnership(MULTISIG);
        console.log("Ownership transferred to multi-sig");

        vm.stopBroadcast();

        // Log summary
        console.log("");
        console.log("=== DEPLOYMENT COMPLETE ===");
        console.log("InterestRateModel:", address(interestRateModel));
        console.log("MultiTokenPriceOracle:", address(priceOracle));
        console.log("CrossChainVault:", address(vault));
        console.log("Owner:", MULTISIG);
        console.log("");
        console.log("NEXT STEPS:");
        console.log("1. Verify contracts on Etherscan");
        console.log("2. Configure trusted vaults for cross-chain");
        console.log("3. Add trusted KYC issuers");
        console.log("4. Set compliance mode if needed");
        console.log("5. Monitor initial deposits");
    }
}
