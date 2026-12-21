// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test, console2} from "forge-std/Test.sol";
import {AggregatorV3Interface} from "cross-chain/interfaces/AggregatorV3Interface.sol";
import {ChainlinkOracle} from "cross-chain/lending/oracles/ChainlinkOracle.sol";

/// @notice Live fork tests of the lending oracle against real Chainlink feeds.
/// @dev Gated behind E2E_LIVE=1 (Hard rule 8). Without it every test is reported as SKIPPED
///      with the reason. With it, ETH_RPC_URL and BASE_RPC_URL must be set, and a
///      missing URL FAILS the test rather than skipping it.
///
///      E2E_LIVE=1 ETH_RPC_URL=... BASE_RPC_URL=... forge test --match-path '*fork*' -vv
contract ChainlinkOracleForkTest is Test {
    // Ethereum mainnet
    address internal constant ETH_ETH_USD = 0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419; // heartbeat 1h
    address internal constant ETH_USDC_USD = 0x8fFfFfd4AfB6115b954Bd326cbe7B4BA576818f6; // heartbeat 24h
    // Base mainnet
    address internal constant BASE_ETH_USD = 0x71041dddad3595F9CEd3DcCFBe3D1F4b0a16Bb70; // heartbeat 20m
    address internal constant BASE_USDC_USD = 0x7e860098F58bBFC8648a4311b374B1D669a2bc6B; // heartbeat 24h
    address internal constant BASE_SEQUENCER = 0xBCF85224fc0756B9Fa45aA7892530B47e10b6433;

    function _live(string memory rpcVar) internal returns (bool) {
        if (keccak256(bytes(vm.envOr("E2E_LIVE", string("")))) != keccak256("1")) {
            vm.skip(true, string.concat("live Chainlink fork test: set E2E_LIVE=1 and ", rpcVar, " to run it"));
            return false;
        }
        string memory rpc = vm.envOr(rpcVar, string(""));
        require(bytes(rpc).length != 0, string.concat("E2E_LIVE=1 but ", rpcVar, " is not set"));
        vm.createSelectFork(rpc);
        return true;
    }

    function _assertSaneEthPrice(ChainlinkOracle oracle) internal view {
        uint256 usdcPerEth = 1e18 * oracle.price() / 1e36;
        console2.log("Live price, USDC units per 1 WETH:", usdcPerEth);
        // Wide sanity band: the point is decimals and wiring, not today's price.
        assertGt(usdcPerEth, 100e6, "ETH above $100");
        assertLt(usdcPerEth, 100_000e6, "ETH below $100,000");
    }

    function test_Fork_EthereumEthUsdcMarket() public {
        if (!_live("ETH_RPC_URL")) return;
        ChainlinkOracle oracle = new ChainlinkOracle(
            ChainlinkOracle.Config({
                collateral: ChainlinkOracle.FeedConfig(AggregatorV3Interface(ETH_ETH_USD), 1 hours + 10 minutes, 1, 0),
                loan: ChainlinkOracle.FeedConfig(AggregatorV3Interface(ETH_USDC_USD), 1 days + 1 hours, 0.9e8, 1.1e8),
                sequencer: AggregatorV3Interface(address(0)),
                sequencerGracePeriod: 0,
                collateralTokenDecimals: 18,
                loanTokenDecimals: 6
            })
        );
        _assertSaneEthPrice(oracle);
    }

    function test_Fork_BaseEthUsdcMarketWithSequencerCheck() public {
        if (!_live("BASE_RPC_URL")) return;
        ChainlinkOracle oracle = new ChainlinkOracle(
            ChainlinkOracle.Config({
                collateral: ChainlinkOracle.FeedConfig(
                    AggregatorV3Interface(BASE_ETH_USD), 20 minutes + 10 minutes, 1, 0
                ),
                loan: ChainlinkOracle.FeedConfig(AggregatorV3Interface(BASE_USDC_USD), 1 days + 1 hours, 0.9e8, 1.1e8),
                sequencer: AggregatorV3Interface(BASE_SEQUENCER),
                sequencerGracePeriod: 1 hours,
                collateralTokenDecimals: 18,
                loanTokenDecimals: 6
            })
        );
        _assertSaneEthPrice(oracle);
    }
}
