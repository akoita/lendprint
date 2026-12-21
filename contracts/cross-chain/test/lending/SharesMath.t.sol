// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {SharesMath} from "cross-chain/lending/SharesMath.sol";

/// @notice Rounding properties of the share maths, fuzzed over the market's realistic
///         range. Halmos was tried for these and did not finish: one property ran over 16 minutes
///         in the SMT solver on OpenZeppelin's 512-bit `mulDiv`, so they are fuzz tests instead.
contract SharesMathTest is Test {
    uint256 internal constant MAX_ASSETS = 1e30; // 1e12 tokens at 18 decimals
    uint256 internal constant MAX_SHARES = 1e36;

    /// Depositing then redeeming at once never returns more than was deposited.
    function testFuzz_SupplyThenWithdrawNeverGainsAssets(uint256 assets, uint256 totalAssets, uint256 totalShares)
        public
        pure
    {
        assets = bound(assets, 0, MAX_ASSETS);
        totalAssets = bound(totalAssets, 0, MAX_ASSETS);
        totalShares = bound(totalShares, 0, MAX_SHARES);
        uint256 shares = SharesMath.toSharesDown(assets, totalAssets, totalShares);
        uint256 back = SharesMath.toAssetsDown(shares, totalAssets + assets, totalShares + shares);
        assertLe(back, assets);
    }

    /// Borrowing then repaying at once never costs less than was borrowed.
    function testFuzz_BorrowThenRepayNeverOwesLess(uint256 assets, uint256 totalAssets, uint256 totalShares)
        public
        pure
    {
        assets = bound(assets, 0, MAX_ASSETS);
        totalAssets = bound(totalAssets, 0, MAX_ASSETS);
        totalShares = bound(totalShares, 0, MAX_SHARES);
        uint256 shares = SharesMath.toSharesUp(assets, totalAssets, totalShares);
        uint256 owed = SharesMath.toAssetsUp(shares, totalAssets + assets, totalShares + shares);
        assertGe(owed, assets);
    }

    /// Rounding up is never below rounding down, and differs by at most one unit.
    function testFuzz_RoundingDirectionsDifferByAtMostOne(uint256 amount, uint256 totalAssets, uint256 totalShares)
        public
        pure
    {
        amount = bound(amount, 0, MAX_SHARES);
        totalAssets = bound(totalAssets, 0, MAX_ASSETS);
        totalShares = bound(totalShares, 0, MAX_SHARES);
        uint256 down = SharesMath.toAssetsDown(amount, totalAssets, totalShares);
        uint256 up = SharesMath.toAssetsUp(amount, totalAssets, totalShares);
        assertGe(up, down);
        assertLe(up - down, 1);
        uint256 sharesDown = SharesMath.toSharesDown(amount, totalAssets, totalShares);
        uint256 sharesUp = SharesMath.toSharesUp(amount, totalAssets, totalShares);
        assertGe(sharesUp, sharesDown);
        assertLe(sharesUp - sharesDown, 1);
    }
}
