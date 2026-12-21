// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {RegressionBase} from "./RegressionBase.sol";

/// @title Flaw 1: no safety margin between the borrow limit and liquidation (#330)
/// @notice `CrossChainVaultBase.getHealthFactor` (lines 513 to 539) is the only risk check.
///         `_borrow` (line 277) allows a borrow while it is >= 100, and `liquidate` (line 428)
///         allows liquidation once it is < 100. With one threshold for both, a borrower at the
///         limit is liquidated by the smallest adverse price move.
contract BorrowLimitEqualsLiquidationThresholdTest is RegressionBase {
    function test_KnownFlaw_BorrowAtLimitIsLiquidatableAfterTinyPriceMove() public {
        // 10 WETH at $2,000 = $20,000 of collateral, weighted at 80% = $16,000.
        // Health factor = 16,000 * 80 / debt, so the borrow limit is exactly $12,800.
        _deposit(supplier, usdc, 20_000e18);
        _deposit(borrower, weth, 10e18);

        vm.prank(borrower);
        vault.borrow(address(usdc), 12_800e18);
        assertEq(vault.getHealthFactor(borrower), 100, "borrowed exactly at the limit");

        // WETH moves down by 0.1%: $2,000 -> $1,998.
        oracle.setPrice(address(weth), 1_998e18);
        uint256 healthAfterMove = vault.getHealthFactor(borrower);
        assertEq(healthAfterMove, 99, "a 0.1% move crosses the liquidation line");

        // And a liquidator really can take the position.
        usdc.mint(liquidator, 6_400e18);
        vm.startPrank(liquidator);
        usdc.approve(address(vault), 6_400e18);
        vault.liquidate(borrower, address(usdc), 6_400e18, address(weth));
        vm.stopPrank();

        // 6,400 USDC of debt * 1.05 bonus / $1,998 = 3.3633... WETH seized from the borrower.
        assertApproxEqAbs(weth.balanceOf(liquidator), 3_363_363_363_363_363_363, 1, "collateral seized");

        // Correct behaviour: a position opened at the maximum loan-to-value survives a small
        // move, because the liquidation threshold sits strictly above the borrow limit.
        _assertKnownFlaw("borrow limit equals liquidation threshold", healthAfterMove >= 100);
    }
}
