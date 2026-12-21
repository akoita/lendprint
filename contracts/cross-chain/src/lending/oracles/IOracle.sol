// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

/// @title IOracle
/// @notice Price source for one isolated lending market (one collateral token, one loan token).
/// @dev `price()` returns how many loan-token base units one collateral-token base unit is
///      worth, scaled by 1e36: `loanValue = collateralAmount * price() / 1e36`. It reverts with
///      one of the typed errors below whenever the price cannot be trusted; it never returns a
///      fallback value. Callers decide which actions need a price (see docs/02_Architecture/
///      architecture/LENDING_CORE.md, "Oracle failure behaviour").
interface IOracle {
    /// @notice Collateral price in loan-token units, scaled by 1e36. Reverts when untrusted.
    function price() external view returns (uint256);
}

/// @notice The feed's last update is older than its allowed maximum age.
error StalePrice(address feed, uint256 updatedAt, uint256 maxAge);
/// @notice The feed answered zero or a negative number.
error InvalidPrice(address feed, int256 answer);
/// @notice The feed's latest round is not complete.
error IncompleteRound(address feed, uint80 roundId, uint80 answeredInRound);
/// @notice The feed's answer is outside the bounds configured for it.
error PriceOutOfBounds(address feed, uint256 answer, uint256 minAnswer, uint256 maxAnswer);
/// @notice The L2 sequencer is reported down.
error SequencerDown();
/// @notice The L2 sequencer restarted less than the grace period ago.
error SequencerGracePeriod(uint256 restartedAt, uint256 gracePeriod);
/// @notice The exchange-rate source returned zero.
error InvalidExchangeRate();
/// @notice Constructor parameters are inconsistent.
error InvalidOracleConfig();
