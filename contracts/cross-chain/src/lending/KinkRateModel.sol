// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {IRateModel} from "./IRateModel.sol";

/// @title KinkRateModel
/// @notice Utilisation-based borrow rate with one kink. Immutable.
/// @dev Rates are stored per year (1e18 scale) and divided by the year length last, so no
///      precision is lost to an early division.
///      rate(u) = base + slope1 * u / kink                          for u <= kink
///      rate(u) = base + slope1 + slope2 * (u - kink) / (1 - kink)  for u >  kink
contract KinkRateModel is IRateModel {
    uint256 internal constant WAD = 1e18;
    uint256 internal constant YEAR = 365 days;

    uint256 public immutable baseRatePerYear;
    uint256 public immutable slope1PerYear;
    uint256 public immutable slope2PerYear;
    /// @notice Utilisation at the kink, 1e18 scale, strictly between 0 and 1.
    uint256 public immutable kink;

    error InvalidRateModel();

    /// @param baseRatePerYear_ Rate at zero utilisation (1e18 = 100% a year).
    /// @param slope1PerYear_ Rate added between zero utilisation and the kink.
    /// @param slope2PerYear_ Rate added between the kink and full utilisation.
    /// @param kink_ Utilisation at the kink (1e18 scale).
    constructor(uint256 baseRatePerYear_, uint256 slope1PerYear_, uint256 slope2PerYear_, uint256 kink_) {
        if (kink_ == 0 || kink_ >= WAD) revert InvalidRateModel();
        baseRatePerYear = baseRatePerYear_;
        slope1PerYear = slope1PerYear_;
        slope2PerYear = slope2PerYear_;
        kink = kink_;
    }

    /// @inheritdoc IRateModel
    // slither-disable-next-line divide-before-multiply (utilisation is a 1e18 ratio; reviewed in SLITHER_BASELINE.md)
    function borrowRate(uint256 totalSupplyAssets, uint256 totalBorrowAssets) external view returns (uint256) {
        if (totalBorrowAssets == 0 || totalSupplyAssets == 0) return baseRatePerYear / YEAR;
        uint256 utilisation = totalBorrowAssets * WAD / totalSupplyAssets;
        if (utilisation > WAD) utilisation = WAD;
        uint256 perYear = utilisation <= kink
            ? baseRatePerYear + slope1PerYear * utilisation / kink
            : baseRatePerYear + slope1PerYear + slope2PerYear * (utilisation - kink) / (WAD - kink);
        return perYear / YEAR;
    }
}
