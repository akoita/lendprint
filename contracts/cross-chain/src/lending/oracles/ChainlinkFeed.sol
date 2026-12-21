// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {AggregatorV3Interface} from "cross-chain/interfaces/AggregatorV3Interface.sol";
import {
    StalePrice,
    InvalidPrice,
    IncompleteRound,
    PriceOutOfBounds,
    SequencerDown,
    SequencerGracePeriod
} from "./IOracle.sol";

/// @title ChainlinkFeed
/// @notice Reads a Chainlink-style aggregator and rejects every answer that cannot be trusted.
library ChainlinkFeed {
    /// @notice Latest answer of `feed`, in the feed's own decimals.
    /// @param maxAge Maximum seconds since the last update: the feed heartbeat plus a margin.
    /// @param minAnswer Lowest acceptable answer (inclusive). Use 1 for "any positive answer".
    /// @param maxAnswer Highest acceptable answer (inclusive). Use 0 for no upper bound.
    // slither-disable-next-line unused-return (startedAt is not needed; reviewed in SLITHER_BASELINE.md)
    function read(AggregatorV3Interface feed, uint256 maxAge, uint256 minAnswer, uint256 maxAnswer)
        internal
        view
        returns (uint256)
    {
        (uint80 roundId, int256 answer,, uint256 updatedAt, uint80 answeredInRound) = feed.latestRoundData();

        if (answer <= 0) revert InvalidPrice(address(feed), answer);
        if (updatedAt == 0 || answeredInRound < roundId) {
            revert IncompleteRound(address(feed), roundId, answeredInRound);
        }
        // A timestamp in the future is as untrustworthy as an old one.
        if (updatedAt > block.timestamp || block.timestamp - updatedAt > maxAge) {
            revert StalePrice(address(feed), updatedAt, maxAge);
        }

        uint256 value = uint256(answer);
        if (value < minAnswer || (maxAnswer != 0 && value > maxAnswer)) {
            revert PriceOutOfBounds(address(feed), value, minAnswer, maxAnswer);
        }
        return value;
    }

    /// @notice Reverts unless the L2 sequencer has been up for longer than `gracePeriod`.
    /// @dev Chainlink sequencer uptime feeds answer 0 when up and 1 when down; `startedAt` is the
    ///      time of the last status change. A zero `startedAt` is an uninitialised round.
    ///      `sequencer == address(0)` means the chain has no sequencer (Ethereum mainnet).
    // slither-disable-next-line unused-return (round ids are not needed; reviewed in SLITHER_BASELINE.md)
    function checkSequencer(AggregatorV3Interface sequencer, uint256 gracePeriod) internal view {
        if (address(sequencer) == address(0)) return;
        (, int256 status, uint256 startedAt,,) = sequencer.latestRoundData();
        if (status != 0 || startedAt == 0) revert SequencerDown();
        if (block.timestamp - startedAt <= gracePeriod) revert SequencerGracePeriod(startedAt, gracePeriod);
    }
}
