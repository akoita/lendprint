// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

/// @title CCIPChainSelectors
/// @notice Single source of truth for Chainlink CCIP chain selectors.
/// @dev Selectors come from the official CCIP directory:
///      https://docs.chain.link/ccip/directory/testnet
///      The Nov-2025 outage (#46, contracts/BRIDGE_STATUS.md) was caused by a
///      wrong Amoy selector living only in a deploy script; tests and scripts
///      MUST both read from here so config drift is impossible.
library CCIPChainSelectors {
    /// @dev Ethereum Sepolia (chain id 11155111)
    uint64 internal constant ETHEREUM_SEPOLIA = 16015286601757825753;
    /// @dev Polygon Amoy (chain id 80002)
    uint64 internal constant POLYGON_AMOY = 16281711391670634445;
    /// @dev Base Sepolia (chain id 84532) — chain B per the 2026-07 strategy review
    uint64 internal constant BASE_SEPOLIA = 10344971235874465080;
    /// @dev Arbitrum Sepolia (chain id 421614)
    uint64 internal constant ARBITRUM_SEPOLIA = 3478487238524512106;

    /// @notice Canonical testnet configuration for the CCIPAdapter constructor.
    /// @dev Chain names follow the repo-wide simplified convention used by
    ///      BridgeManager routing ("ethereum", "polygon", "base", "arbitrum").
    function testnetConfig() internal pure returns (uint64[] memory selectors, string[] memory names) {
        selectors = new uint64[](4);
        names = new string[](4);
        selectors[0] = ETHEREUM_SEPOLIA;
        names[0] = "ethereum";
        selectors[1] = POLYGON_AMOY;
        names[1] = "polygon";
        selectors[2] = BASE_SEPOLIA;
        names[2] = "base";
        selectors[3] = ARBITRUM_SEPOLIA;
        names[3] = "arbitrum";
    }
}
