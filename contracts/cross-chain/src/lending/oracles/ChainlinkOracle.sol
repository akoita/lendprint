// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {AggregatorV3Interface} from "cross-chain/interfaces/AggregatorV3Interface.sol";
import {IOracle, InvalidOracleConfig} from "./IOracle.sol";
import {ChainlinkFeed} from "./ChainlinkFeed.sol";

/// @title ChainlinkOracle
/// @notice Prices a market's collateral in its loan token from two USD feeds, with staleness,
///         round, bounds and L2 sequencer checks. Immutable: no owner, no setters.
/// @dev price = collateralUsd / loanUsd, rescaled to loan-token units per collateral-token unit
///      times 1e36. If `loanFeed` is unset the loan token is treated as exactly 1 USD; only use
///      that for a market whose loan token is the feed's quote currency.
contract ChainlinkOracle is IOracle {
    using ChainlinkFeed for AggregatorV3Interface;

    /// @notice Settings for one price feed.
    /// @param feed Aggregator address. For the loan feed, address(0) means "1 unit = 1 USD".
    /// @param maxAge Heartbeat plus margin, in seconds.
    /// @param minAnswer Lowest accepted answer, in feed decimals (at least 1).
    /// @param maxAnswer Highest accepted answer, in feed decimals (0 for no upper bound).
    struct FeedConfig {
        AggregatorV3Interface feed;
        uint256 maxAge;
        uint256 minAnswer;
        uint256 maxAnswer;
    }

    /// @notice Full constructor configuration.
    struct Config {
        FeedConfig collateral;
        FeedConfig loan;
        AggregatorV3Interface sequencer;
        uint256 sequencerGracePeriod;
        uint8 collateralTokenDecimals;
        uint8 loanTokenDecimals;
    }

    AggregatorV3Interface public immutable collateralFeed;
    uint256 public immutable collateralMaxAge;
    uint256 public immutable collateralMinAnswer;
    uint256 public immutable collateralMaxAnswer;

    AggregatorV3Interface public immutable loanFeed;
    uint256 public immutable loanMaxAge;
    uint256 public immutable loanMinAnswer;
    uint256 public immutable loanMaxAnswer;

    AggregatorV3Interface public immutable sequencer;
    uint256 public immutable sequencerGracePeriod;

    /// @notice 10^(36 + loanTokenDecimals + loanFeedDecimals - collateralTokenDecimals - collateralFeedDecimals).
    uint256 public immutable scaleFactor;

    constructor(Config memory config) {
        if (address(config.collateral.feed) == address(0) || config.collateral.maxAge == 0) {
            revert InvalidOracleConfig();
        }
        if (address(config.loan.feed) != address(0) && config.loan.maxAge == 0) revert InvalidOracleConfig();
        if (config.collateral.minAnswer == 0 || (address(config.loan.feed) != address(0) && config.loan.minAnswer == 0))
        {
            revert InvalidOracleConfig();
        }
        if (config.collateral.maxAnswer != 0 && config.collateral.maxAnswer < config.collateral.minAnswer) {
            revert InvalidOracleConfig();
        }
        if (config.loan.maxAnswer != 0 && config.loan.maxAnswer < config.loan.minAnswer) revert InvalidOracleConfig();

        collateralFeed = config.collateral.feed;
        collateralMaxAge = config.collateral.maxAge;
        collateralMinAnswer = config.collateral.minAnswer;
        collateralMaxAnswer = config.collateral.maxAnswer;

        loanFeed = config.loan.feed;
        loanMaxAge = config.loan.maxAge;
        loanMinAnswer = config.loan.minAnswer;
        loanMaxAnswer = config.loan.maxAnswer;

        sequencer = config.sequencer;
        sequencerGracePeriod = config.sequencerGracePeriod;

        uint256 loanFeedDecimals = address(config.loan.feed) == address(0) ? 0 : config.loan.feed.decimals();
        uint256 up = 36 + uint256(config.loanTokenDecimals) + loanFeedDecimals;
        uint256 down = uint256(config.collateralTokenDecimals) + config.collateral.feed.decimals();
        if (down > up || up - down > 76) revert InvalidOracleConfig();
        scaleFactor = 10 ** (up - down);
    }

    /// @inheritdoc IOracle
    function price() external view returns (uint256) {
        ChainlinkFeed.checkSequencer(sequencer, sequencerGracePeriod);
        uint256 loanUsd = address(loanFeed) == address(0) ? 1 : loanFeed.read(loanMaxAge, loanMinAnswer, loanMaxAnswer);
        return Math.mulDiv(scaleFactor, _collateralUsd(), loanUsd);
    }

    /// @dev Collateral USD answer in the collateral feed's decimals. Overridden by composites.
    function _collateralUsd() internal view virtual returns (uint256) {
        return collateralFeed.read(collateralMaxAge, collateralMinAnswer, collateralMaxAnswer);
    }
}
