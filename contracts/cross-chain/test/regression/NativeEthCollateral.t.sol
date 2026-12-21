// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {RegressionBase} from "./RegressionBase.sol";

/// @title Flaw 4: native ETH collateral cannot be liquidated, and `borrowETH` lends it out (#330)
/// @notice `liquidate` (`CrossChainVaultBase` lines 417 to 465) seizes ERC-20 collateral only,
///         so a position backed by native ETH (`deposit()`) has no liquidation path.
///         `borrowETH` (`CrossChainVault` lines 449 to 473) pays out of the vault's whole ETH
///         balance, which is other users' collateral, and never accrues interest on the debt.
contract NativeEthCollateralTest is RegressionBase {
    address internal alice = makeAddr("alice");

    function test_KnownFlaw_NativeEthCollateralCannotBeLiquidated() public {
        // 1 ETH at $2,000 (weighted 80% = $1,600) backs a 1,000 USDC loan.
        _deposit(supplier, usdc, 5_000e18);
        vm.deal(borrower, 1 ether);
        vm.startPrank(borrower);
        vault.deposit{value: 1 ether}();
        vault.borrow(address(usdc), 1_000e18);
        vm.stopPrank();

        // ETH halves: health factor 800 * 80 / 1,000 = 64, well under the line.
        oracle.setPrice(address(0), 1_000e18);
        oracle.setPrice(address(weth), 1_000e18);
        assertEq(vault.getHealthFactor(borrower), 64);

        usdc.mint(liquidator, 500e18);
        vm.startPrank(liquidator);
        usdc.approve(address(vault), 500e18);

        // Native ETH is not a "supported token", so it cannot be named as collateral...
        bool liquidatedAsNative = true;
        try vault.liquidate(borrower, address(usdc), 500e18, address(0)) {}
        catch Error(string memory reason) {
            assertEq(reason, "Token not supported");
            liquidatedAsNative = false;
        }
        // ...and the borrower holds no ERC-20 collateral to seize instead.
        bool liquidatedAsToken = true;
        try vault.liquidate(borrower, address(usdc), 500e18, address(weth)) {}
        catch Error(string memory reason) {
            assertEq(reason, "Insufficient collateral");
            liquidatedAsToken = false;
        }
        vm.stopPrank();

        // Correct behaviour: every unhealthy position can be liquidated.
        _assertKnownFlaw("native ETH collateral cannot be liquidated", liquidatedAsNative || liquidatedAsToken);
    }

    function test_KnownFlaw_BorrowEthLendsOtherUsersCollateral() public {
        // Alice posts 10 ETH as collateral. She is not a lender.
        vm.deal(alice, 10 ether);
        vm.prank(alice);
        vault.deposit{value: 10 ether}();

        // The borrower posts USDC and takes 1 ETH, which can only come from Alice's collateral.
        _deposit(borrower, usdc, 10_000e18);
        vm.prank(borrower);
        vault.borrowETH(1 ether);
        assertEq(address(vault).balance, 9 ether);

        // Alice, who owes nothing, can no longer withdraw her own collateral.
        bool aliceCanWithdraw = true;
        vm.prank(alice);
        try vault.withdraw(10 ether) {}
        catch Error(string memory reason) {
            assertEq(reason, "Transfer failed");
            aliceCanWithdraw = false;
        }

        // Correct behaviour: collateral is never lent out; borrowers draw on supplied liquidity.
        _assertKnownFlaw("borrowETH lends other users' collateral", aliceCanWithdraw);
    }

    function test_KnownFlaw_BorrowEthChargesNoInterest() public {
        vm.deal(alice, 10 ether);
        vm.prank(alice);
        vault.deposit{value: 10 ether}();
        _deposit(borrower, usdc, 10_000e18);
        vm.prank(borrower);
        vault.borrowETH(1 ether);

        vm.warp(block.timestamp + 365 days);

        // A year later the borrower can close the loan for exactly what they took.
        uint256 debtAfterOneYear = vault.ethBorrowed(borrower);
        assertEq(debtAfterOneYear, 1 ether, "no interest accrued in a year");
        vm.deal(borrower, 1 ether);
        vm.prank(borrower);
        vault.repayETH{value: 1 ether}();
        assertEq(vault.ethBorrowed(borrower), 0, "loan closed at principal");

        // Correct behaviour: every borrow accrues interest.
        _assertKnownFlaw("borrowETH charges no interest", debtAfterOneYear > 1 ether);
    }
}
