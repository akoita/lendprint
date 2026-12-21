// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {RegressionBase} from "./RegressionBase.sol";

/// @title Flaw 2: debt is recorded as a USD snapshot taken at borrow time (#330)
/// @notice `_borrow` adds `convertTokenToUSD(token, amount)` to `positions[user].borrowed`
///         (lines 272 to 273) and `repay` subtracts the USD value at repay time (lines 305 to
///         310). The health factor reads that frozen USD figure, so when the borrowed asset
///         appreciates the recorded debt no longer matches what is owed.
contract DebtIsUsdSnapshotTest is RegressionBase {
    function test_KnownFlaw_DebtValueIgnoresPriceOfBorrowedAsset() public {
        // Borrower posts 4,000 USDC ($3,200 weighted at 80%) and borrows 1 WETH at $2,000.
        _deposit(supplier, weth, 10e18);
        _deposit(borrower, usdc, 4_000e18);

        vm.prank(borrower);
        vault.borrow(address(weth), 1e18);
        assertEq(vault.getHealthFactor(borrower), 128, "3,200 * 80 / 2,000");

        // WETH doubles. The borrower still owes 1 WETH, now worth $4,000.
        oracle.setPrice(address(weth), 4_000e18);
        (, uint256 wethOwed,,,,) = vault.tokenCollateral(borrower, address(weth));
        assertEq(wethOwed, 1e18, "token debt is unchanged");

        uint256 reportedHealth = vault.getHealthFactor(borrower);
        uint256 trueHealth = (3_200e18 * 80) / oracle.convertTokenToUSD(address(weth), wethOwed);
        assertEq(reportedHealth, 128, "vault still prices the debt at $2,000");
        assertEq(trueHealth, 64, "real health factor is below the liquidation line");

        // The undercollateralised position cannot be liquidated.
        weth.mint(liquidator, 0.5e18);
        vm.startPrank(liquidator);
        weth.approve(address(vault), 0.5e18);
        vm.expectRevert("Position healthy");
        vault.liquidate(borrower, address(weth), 0.5e18, address(usdc));
        vm.stopPrank();

        // Correct behaviour: debt is stored in tokens and valued at the current price.
        _assertKnownFlaw("debt stored as a USD snapshot", reportedHealth == trueHealth);
    }
}
