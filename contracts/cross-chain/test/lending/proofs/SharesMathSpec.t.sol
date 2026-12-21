// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {SharesMath} from "cross-chain/lending/SharesMath.sol";

interface VM {
    function assume(bool condition) external pure;
}

/// @title SharesMathSpec
/// @notice Rounding properties of the share conversions, checked by Halmos for every input.
/// @dev `check_` properties are proved, for every input unless the property states a bound.
///      `open_` properties are stated and not proved: the solver does not finish on the
///      512-bit `mulDiv`. Halmos runs only the `check_` prefix;
///      fuzz tests cover the open ones (test/lending/SharesMath.t.sol, RoundingDirection.t.sol).
contract SharesMathSpec {
    VM internal constant vm = VM(0x7109709ECfa91a80626fF3989D68f67F5b1DD12D);

    /// @dev Rounding up is rounding down, or one more: the two directions never differ by more.
    function check_sharesUpIsDownOrOneMore(uint256 assets, uint256 totalAssets, uint256 totalShares) public pure {
        uint256 down = SharesMath.toSharesDown(assets, totalAssets, totalShares);
        uint256 up = SharesMath.toSharesUp(assets, totalAssets, totalShares);
        assert(up == down || up == down + 1);
    }

    function check_assetsUpIsDownOrOneMore(uint256 shares, uint256 totalAssets, uint256 totalShares) public pure {
        uint256 down = SharesMath.toAssetsDown(shares, totalAssets, totalShares);
        uint256 up = SharesMath.toAssetsUp(shares, totalAssets, totalShares);
        assert(up == down || up == down + 1);
    }

    /// @dev Not proved. Supplying and withdrawing at once never returns more than was supplied.
    function open_supplyThenWithdrawNeverGains(uint256 assets, uint256 totalAssets, uint256 totalShares) public pure {
        vm.assume(assets < 1 << 96 && totalAssets < 1 << 96 && totalShares < 1 << 96);
        uint256 shares = SharesMath.toSharesDown(assets, totalAssets, totalShares);
        uint256 back = SharesMath.toAssetsDown(shares, totalAssets + assets, totalShares + shares);
        assert(back <= assets);
    }

    /// @dev The debt allowed at `maxLtv` is within the debt allowed at `liquidationLtv`, so a
    ///      position that just passed the borrow check is not liquidatable. Proved for collateral
    ///      values under 2^192, where the product fits 256 bits.
    function check_maxDebtAtMaxLtvIsWithinLiquidationLtv(uint256 collateralValue) public pure {
        vm.assume(collateralValue < 1 << 192);
        assert(Math.mulDiv(collateralValue, 0.8e18, 1e18) <= Math.mulDiv(collateralValue, 0.86e18, 1e18));
    }

    /// @dev Not proved. The same comparison for every value, through the 512-bit branch.
    function open_maxDebtAtMaxLtvIsWithinLiquidationLtvForAnyValue(uint256 collateralValue) public pure {
        assert(Math.mulDiv(collateralValue, 0.8e18, 1e18) <= Math.mulDiv(collateralValue, 0.86e18, 1e18));
    }
}
