// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Script, console} from "forge-std/Script.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {AggregatorV3Interface} from "cross-chain/interfaces/AggregatorV3Interface.sol";
import {LendingMarket} from "cross-chain/lending/LendingMarket.sol";
import {KinkRateModel} from "cross-chain/lending/KinkRateModel.sol";
import {ChainlinkOracle} from "cross-chain/lending/oracles/ChainlinkOracle.sol";
import {TestAggregator} from "../test/lending/OracleTestDoubles.sol";
import {TestToken} from "../test/lending/LendingMarketBase.sol";

/// @title DeployLendingMarketLocal
/// @notice Deploys one WETH/USDC lending market to a local Anvil chain, and writes every
///         address to `contracts/deployments/lending-<chainId>.json` (contract name to address)
///         so the test harness and the demo stack read addresses instead of hardcoding them.
/// @dev forge script script/DeployLendingMarketLocal.s.sol --rpc-url http://localhost:8545 --broadcast
contract DeployLendingMarketLocal is Script {
    function run() external returns (LendingMarket market) {
        require(block.chainid == 31337, "local Anvil only: this script deploys test tokens and feeds");
        vm.startBroadcast();

        TestToken weth = new TestToken("WETH", 18);
        TestToken usdc = new TestToken("USDC", 6);
        // MOCK: local Anvil only. Hand-set Chainlink-style feeds; never deploy to a public network.
        TestAggregator ethUsd = new TestAggregator(8, 2_000e8);
        // MOCK: local Anvil only. Hand-set Chainlink-style feeds; never deploy to a public network.
        TestAggregator usdcUsd = new TestAggregator(8, 1e8);

        // The local feeds never update by themselves, so their maximum age is a year.
        ChainlinkOracle oracle = new ChainlinkOracle(
            ChainlinkOracle.Config({
                collateral: ChainlinkOracle.FeedConfig(AggregatorV3Interface(address(ethUsd)), 365 days, 1, 0),
                loan: ChainlinkOracle.FeedConfig(AggregatorV3Interface(address(usdcUsd)), 365 days, 0.9e8, 1.1e8),
                sequencer: AggregatorV3Interface(address(0)),
                sequencerGracePeriod: 0,
                collateralTokenDecimals: 18,
                loanTokenDecimals: 6
            })
        );
        KinkRateModel rateModel = new KinkRateModel(0, 0.04e18, 0.6e18, 0.8e18);
        market = new LendingMarket(
            LendingMarket.Params({
                loanToken: IERC20(address(usdc)),
                collateralToken: IERC20(address(weth)),
                oracle: oracle,
                rateModel: rateModel,
                maxLtv: 0.8e18,
                liquidationLtv: 0.86e18,
                liquidationIncentive: 1.05e18
            })
        );
        vm.stopBroadcast();

        string memory key = "lending";
        vm.serializeAddress(key, "WETH", address(weth));
        vm.serializeAddress(key, "USDC", address(usdc));
        vm.serializeAddress(key, "EthUsdFeed", address(ethUsd));
        vm.serializeAddress(key, "UsdcUsdFeed", address(usdcUsd));
        vm.serializeAddress(key, "ChainlinkOracle", address(oracle));
        vm.serializeAddress(key, "KinkRateModel", address(rateModel));
        string memory json = vm.serializeAddress(key, "LendingMarket", address(market));
        string memory path =
            string.concat(vm.projectRoot(), "/../deployments/lending-", vm.toString(block.chainid), ".json");
        vm.writeJson(json, path);
        console.log("Addresses written to", path);
    }
}
