// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {AggregatorV3Interface} from "cross-chain/interfaces/AggregatorV3Interface.sol";
import {IExchangeRateSource} from "cross-chain/lending/oracles/ExchangeRateOracle.sol";

/// @notice Settable Chainlink-style aggregator for unit tests. Also used as a sequencer
///         uptime feed (answer 0 = up, 1 = down; startedAt = last status change).
contract TestAggregator is AggregatorV3Interface {
    uint8 public immutable decimals;
    uint80 public roundId = 1;
    int256 public answer;
    uint256 public startedAt;
    uint256 public updatedAt;
    uint80 public answeredInRound = 1;

    constructor(uint8 decimals_, int256 answer_) {
        decimals = decimals_;
        set(answer_, block.timestamp);
    }

    function set(int256 answer_, uint256 updatedAt_) public {
        roundId++;
        answeredInRound = roundId;
        answer = answer_;
        startedAt = updatedAt_;
        updatedAt = updatedAt_;
    }

    function setIncomplete() external {
        roundId++;
    }

    function description() external pure returns (string memory) {
        return "test aggregator";
    }

    function version() external pure returns (uint256) {
        return 4;
    }

    function getRoundData(uint80) external view returns (uint80, int256, uint256, uint256, uint80) {
        return (roundId, answer, startedAt, updatedAt, answeredInRound);
    }

    function latestRoundData() external view returns (uint80, int256, uint256, uint256, uint80) {
        return (roundId, answer, startedAt, updatedAt, answeredInRound);
    }
}

/// @notice Settable exchange-rate source (1e18 scale) for unit tests.
contract TestRateSource is IExchangeRateSource {
    uint256 public exchangeRate;

    constructor(uint256 rate) {
        exchangeRate = rate;
    }

    function setRate(uint256 rate) external {
        exchangeRate = rate;
    }
}
