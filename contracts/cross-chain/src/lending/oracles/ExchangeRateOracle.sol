// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ChainlinkOracle} from "./ChainlinkOracle.sol";
import {InvalidExchangeRate, InvalidOracleConfig} from "./IOracle.sol";

/// @notice A token that reports how much of its underlying one whole token is worth.
interface IExchangeRateSource {
    /// @notice Underlying per token, scaled by 1e18 (for example wstETH's `stEthPerToken()`).
    function exchangeRate() external view returns (uint256);
}

/// @title ExchangeRateOracle
/// @notice Prices a wrapped or yield-bearing collateral token through its underlying's USD feed
///         and the token's own exchange rate, with the rate's growth capped.
/// @dev An exchange rate reported by the token itself can be pushed up in one transaction (a
///      donation or a manipulated rebase). The rate used is therefore
///      `min(reported, snapshotRate * (1 + maxYearlyGrowth * elapsed / 365 days))`.
///      Decreases pass through unchanged, so a slashing event lowers the price at once.
contract ExchangeRateOracle is ChainlinkOracle {
    uint256 internal constant WAD = 1e18;
    uint256 internal constant BPS = 10_000;

    IExchangeRateSource public immutable rateSource;
    /// @notice Exchange rate at deployment (1e18 scale), the base of the growth cap.
    uint256 public immutable snapshotRate;
    uint256 public immutable snapshotTimestamp;
    /// @notice Maximum yearly growth of the rate above the snapshot, in basis points.
    uint256 public immutable maxYearlyGrowthBps;

    constructor(Config memory config, IExchangeRateSource source, uint256 maxYearlyGrowthBps_) ChainlinkOracle(config) {
        if (address(source) == address(0) || maxYearlyGrowthBps_ == 0) revert InvalidOracleConfig();
        uint256 rate = source.exchangeRate();
        if (rate == 0) revert InvalidExchangeRate();
        rateSource = source;
        snapshotRate = rate;
        snapshotTimestamp = block.timestamp;
        maxYearlyGrowthBps = maxYearlyGrowthBps_;
    }

    /// @notice Highest exchange rate accepted right now.
    function maxExchangeRate() public view returns (uint256) {
        uint256 growth =
            Math.mulDiv(snapshotRate * maxYearlyGrowthBps, block.timestamp - snapshotTimestamp, BPS * 365 days);
        return snapshotRate + growth;
    }

    /// @notice Exchange rate used for pricing: the reported rate, capped.
    function exchangeRate() public view returns (uint256) {
        uint256 reported = rateSource.exchangeRate();
        if (reported == 0) revert InvalidExchangeRate();
        return Math.min(reported, maxExchangeRate());
    }

    /// @dev Underlying USD answer times the capped exchange rate, still in the feed's decimals.
    function _collateralUsd() internal view override returns (uint256) {
        return Math.mulDiv(super._collateralUsd(), exchangeRate(), WAD);
    }
}
