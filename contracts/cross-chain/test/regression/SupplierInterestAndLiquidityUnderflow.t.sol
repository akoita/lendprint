// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {stdError} from "forge-std/StdError.sol";
import {RegressionBase} from "./RegressionBase.sol";

/// @title Flaw 3: suppliers earn nothing, and pool accounting can underflow (#330)
/// @notice `_accrueInterest` (lines 377 to 410) adds interest to the borrower's debt and to
///         `totalBorrowed`, but never credits it to anyone who supplied the tokens. Because
///         interest grows `totalBorrowed` and not `totalDeposited`, `totalBorrowed` can exceed
///         `totalDeposited`, and the liquidity check in `_borrow` (line 254) then reverts on
///         subtraction instead of reporting insufficient liquidity.
contract SupplierInterestAndLiquidityUnderflowTest is RegressionBase {
    function test_KnownFlaw_SuppliersEarnNoInterest() public {
        _deposit(supplier, usdc, 10_000e18);
        _deposit(borrower, weth, 10e18);

        vm.prank(borrower);
        vault.borrow(address(usdc), 5_000e18);

        // One year at 50% utilisation: 2% base + 50/80 * 4% slope = 4.5% a year.
        vm.warp(block.timestamp + 365 days);

        // The borrower repays everything they owe, interest included.
        usdc.mint(borrower, 1_000e18);
        vm.startPrank(borrower);
        usdc.approve(address(vault), type(uint256).max);
        vault.repay(address(usdc), type(uint256).max);
        vm.stopPrank();
        uint256 interestPaid = usdc.balanceOf(address(vault)) - 10_000e18;
        assertEq(interestPaid, 225e18, "borrower paid 4.5% on 5,000 USDC");

        // The supplier's claim is still exactly what they put in.
        (uint256 supplierClaim,,,,,) = vault.tokenCollateral(supplier, address(usdc));
        assertEq(supplierClaim, 10_000e18, "no interest credited to the supplier");

        vm.prank(supplier);
        vm.expectRevert("Insufficient balance");
        vault.withdrawToken(address(usdc), 10_000e18 + 1);

        // Correct behaviour: interest paid by borrowers (less the reserve cut) accrues to suppliers.
        _assertKnownFlaw("suppliers earn no interest", supplierClaim > 10_000e18);
    }

    function test_KnownFlaw_AccruedInterestMakesBorrowUnderflow() public {
        _deposit(supplier, usdc, 10_000e18);
        _deposit(borrower, weth, 10e18);

        // Borrow all the liquidity, then let a year of interest accrue.
        vm.prank(borrower);
        vault.borrow(address(usdc), 10_000e18);
        vm.warp(block.timestamp + 365 days);

        // Any interaction accrues interest; a 1 wei repay is enough.
        usdc.mint(borrower, 1);
        vm.startPrank(borrower);
        usdc.approve(address(vault), 1);
        vault.repay(address(usdc), 1);
        vm.stopPrank();

        uint256 deposited = vault.totalDeposited(address(usdc));
        uint256 borrowed = vault.totalBorrowed(address(usdc));
        assertGt(borrowed, deposited, "interest pushed totalBorrowed above totalDeposited");

        // A second, well-collateralised borrower now hits an arithmetic panic, not a clear error.
        address second = makeAddr("secondBorrower");
        _deposit(second, weth, 10e18);
        vm.prank(second);
        vm.expectRevert(stdError.arithmeticError);
        vault.borrow(address(usdc), 1);

        // Correct behaviour: outstanding debt never exceeds what the pool accounts for.
        _assertKnownFlaw("totalBorrowed can exceed totalDeposited", borrowed <= deposited);
    }
}
