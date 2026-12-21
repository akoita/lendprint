// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {LendingMarket} from "cross-chain/lending/LendingMarket.sol";
import {LendingMarketBase, TestToken} from "./LendingMarketBase.sol";

/// @title The original vault's known flaws, inverted against the new lending market
/// @notice Each test replays the scenario of a regression test written against the original vault (removed with it; see
///         docs/02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md) and asserts the correct
///         property holds. Flaw 6 (open bridge sending) is closed by removing bridging from the
///         core; the market has no function that sends anything cross-chain.
contract KnownFlawsFixedTest is LendingMarketBase {
    /// Flaw 1. Max borrow at 80% LTV; the price drops 0.1%; liquidation starts only above 86%.
    function test_Fixed_BorrowAtLimitSurvivesTinyPriceMove() public {
        _supply(supplier, 20_000e6);
        _supplyCollateral(borrower, 10e18); // $20,000
        _borrow(borrower, 16_000e6); // exactly 80%

        vm.prank(borrower);
        vm.expectRevert(LendingMarket.InsufficientCollateral.selector);
        market.borrow(1, borrower); // the limit is real

        oracle.setPrice(_priceFor(1_998));
        assertTrue(market.isHealthy(borrower), "0.1% move does not cross the liquidation line");

        usdc.mint(liquidator, 8_000e6);
        vm.startPrank(liquidator);
        usdc.approve(address(market), 8_000e6);
        uint256 shares = market.borrowShares(borrower);
        vm.expectRevert(LendingMarket.HealthyPosition.selector);
        market.liquidate(borrower, shares);
        vm.stopPrank();

        // It takes a ~7% drop to reach the 86% threshold: 16,000 / (10 * 0.86) = $1,860.47.
        oracle.setPrice(_priceFor(1_861));
        assertTrue(market.isHealthy(borrower));
        oracle.setPrice(_priceFor(1_860));
        assertFalse(market.isHealthy(borrower));
    }

    /// Flaw 2. Collateral USDC, debt WETH: when WETH doubles, the debt's value doubles with it.
    function test_Fixed_DebtIsValuedAtCurrentPrice() public {
        TestToken wethLoan = weth;
        TestToken usdcCollateral = usdc;
        // Reverse market: price = WETH units per USDC unit, scaled 1e36. $2,000 => 1e18 / 2,000e6.
        oracle.setPrice(uint256(1e18) * 1e36 / 2_000e6);
        LendingMarket reverse = new LendingMarket(
            LendingMarket.Params({
                loanToken: IERC20(address(wethLoan)),
                collateralToken: IERC20(address(usdcCollateral)),
                oracle: oracle,
                rateModel: rateModel,
                maxLtv: 0.8e18,
                liquidationLtv: 0.86e18,
                liquidationIncentive: 1.05e18
            })
        );

        wethLoan.mint(supplier, 10e18);
        vm.startPrank(supplier);
        wethLoan.approve(address(reverse), 10e18);
        reverse.supply(10e18, supplier);
        vm.stopPrank();

        usdcCollateral.mint(borrower, 4_000e6);
        vm.startPrank(borrower);
        usdcCollateral.approve(address(reverse), 4_000e6);
        reverse.supplyCollateral(4_000e6, borrower);
        reverse.borrow(1e18, borrower); // $2,000 against $4,000: 50% LTV
        vm.stopPrank();
        assertTrue(reverse.isHealthy(borrower));

        oracle.setPrice(uint256(1e18) * 1e36 / 4_000e6); // WETH doubles
        assertEq(reverse.debtOf(borrower), 1e18, "debt stays 1 WETH");
        assertFalse(reverse.isHealthy(borrower), "1 WETH = $4,000 against $4,000 of collateral");

        wethLoan.mint(liquidator, 1e18);
        vm.startPrank(liquidator);
        wethLoan.approve(address(reverse), 1e18);
        (uint256 seized,) = reverse.liquidate(borrower, reverse.borrowShares(borrower) / 2);
        vm.stopPrank();
        assertGt(seized, 0, "the position is liquidatable");
    }

    /// Flaw 3a. Same scenario as the regression test: the supplier earns the interest.
    function test_Fixed_SuppliersEarnInterest() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 5_000e6);
        vm.warp(block.timestamp + 365 days);

        uint256 paid = _repayAll(borrower);
        assertGt(paid, 5_000e6, "borrower paid interest");

        uint256 claim = market.supplyAssetsOf(supplier);
        assertGt(claim, 10_000e6, "supplier claim grew");
        assertApproxEqAbs(claim - 10_000e6, paid - 5_000e6, 1, "all interest went to the supplier");

        uint256 shares = market.supplyShares(supplier);
        vm.prank(supplier);
        (uint256 out,) = market.withdraw(0, shares, supplier);
        assertEq(out, claim);
        assertEq(usdc.balanceOf(supplier), claim);
    }

    /// Flaw 3b. Fully borrowed pool, a year of interest: borrow stays bounded by supply.
    function test_Fixed_InterestNeverPushesBorrowAboveSupply() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 10_000e6);
        vm.warp(block.timestamp + 365 days);
        market.accrueInterest();

        assertGt(market.totalBorrowAssets(), 10_000e6, "interest accrued");
        assertEq(market.totalBorrowAssets(), market.totalSupplyAssets(), "supply grew by the same interest");

        address second = makeAddr("secondBorrower");
        _supplyCollateral(second, 10e18);
        vm.prank(second);
        vm.expectRevert(LendingMarket.InsufficientLiquidity.selector);
        market.borrow(1, second);
    }

    /// Flaw 4a. WETH (wrapped at the edge) collateral is liquidatable once unhealthy.
    function test_Fixed_EthCollateralIsLiquidatable() public {
        _supply(supplier, 5_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_000e6);
        oracle.setPrice(_priceFor(1_000)); // 100% LTV

        (uint256 seized, uint256 repaid) = _liquidate(borrower, market.borrowShares(borrower) / 2);
        assertEq(repaid, 500e6);
        assertEq(seized, 0.525e18, "500 USDC * 1.05 / $1,000");
    }

    /// Flaw 4b. Collateral is never lent: a collateral-only depositor can always withdraw.
    function test_Fixed_CollateralIsNeverLentOut() public {
        address alice = makeAddr("alice");
        _supplyCollateral(alice, 10e18);
        _supply(supplier, 1_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 1_000e6); // all loan liquidity

        vm.prank(alice);
        market.withdrawCollateral(10e18, alice);
        assertEq(weth.balanceOf(alice), 10e18);
    }

    /// Flaw 4c. Every borrow accrues interest.
    function test_Fixed_EveryBorrowAccruesInterest() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 1_000e6);
        vm.warp(block.timestamp + 365 days);
        market.accrueInterest();
        // 10% utilisation: 4% * 0.1 / 0.8 = 0.5% a year.
        assertApproxEqRel(market.debtOf(borrower), 1_005e6, 0.001e18);
    }

    /// Flaw 5. There is no factory: the constructor stores exactly the declared parameters and
    /// rejects inconsistent ones.
    function test_Fixed_DeploymentWiresDeclaredParameters() public view {
        assertEq(address(market.loanToken()), address(usdc));
        assertEq(address(market.collateralToken()), address(weth));
        assertEq(address(market.oracle()), address(oracle));
        assertEq(address(market.rateModel()), address(rateModel));
        assertEq(market.maxLtv(), 0.8e18);
        assertEq(market.liquidationLtv(), 0.86e18);
        assertEq(market.liquidationIncentive(), 1.05e18);
    }
}
