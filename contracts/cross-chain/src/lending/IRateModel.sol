// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

/// @title IRateModel
/// @notice Borrow rate for one lending market.
interface IRateModel {
    /// @notice Borrow rate per second, scaled by 1e18, for the given market totals.
    function borrowRate(uint256 totalSupplyAssets, uint256 totalBorrowAssets) external view returns (uint256);
}
