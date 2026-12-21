// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {LendingMarket} from "cross-chain/lending/LendingMarket.sol";
import {StalePrice} from "cross-chain/lending/oracles/IOracle.sol";
import {LendingMarketBase} from "./LendingMarketBase.sol";

/// @notice Unit and fuzz tests for the isolated lending market.
contract LendingMarketTest is LendingMarketBase {
    // ---------------------------------------------------------------- deployment

    function test_RevertWhen_ParamsInvalid() public {
        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(_params(0.86e18, 0.86e18, 1.05e18)); // maxLtv == liquidationLtv

        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(_params(0, 0.86e18, 1.05e18));

        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(_params(0.8e18, 1e18, 1e18)); // threshold at 100%

        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(_params(0.8e18, 0.86e18, 0.99e18)); // incentive below 1

        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(_params(0.8e18, 0.96e18, 1.05e18)); // 0.96 * 1.05 >= 1

        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(_params(0.5e18, 0.8e18, 1.25e18)); // 0.8 * 1.25 == 1 exactly

        new LendingMarket(_params(0.5e18, 0.8e18, 1e18)); // no bonus is allowed

        LendingMarket.Params memory p = _params(0.8e18, 0.86e18, 1.05e18);
        p.collateralToken = p.loanToken;
        vm.expectRevert(LendingMarket.InvalidParams.selector);
        new LendingMarket(p);
    }

    // ---------------------------------------------------------------- supply side

    function test_SupplyAndWithdrawRoundTrip() public {
        uint256 shares = _supply(supplier, 1_000e6);
        assertEq(shares, 1_000e6 * 1e6, "first deposit: 1e6 virtual shares per unit");
        assertEq(market.supplyAssetsOf(supplier), 1_000e6);

        vm.prank(supplier);
        (uint256 assets, uint256 burned) = market.withdraw(400e6, 0, supplier);
        assertEq(assets, 400e6);
        assertEq(burned, 400e6 * 1e6);
        assertEq(market.totalSupplyAssets(), 600e6);
    }

    function test_RevertWhen_WithdrawExceedsLiquidity() public {
        _supply(supplier, 1_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 600e6);
        vm.prank(supplier);
        vm.expectRevert(LendingMarket.InsufficientLiquidity.selector);
        market.withdraw(500e6, 0, supplier);
    }

    function test_RevertWhen_BothOrNeitherAmountGiven() public {
        vm.expectRevert(LendingMarket.InconsistentInput.selector);
        market.withdraw(1, 1, supplier);
        vm.expectRevert(LendingMarket.InconsistentInput.selector);
        market.repay(0, 0, borrower);
    }

    /// The classic first-depositor attack: deposit 1 unit, donate a large amount, and hope the
    /// next depositor's shares round to zero. Virtual shares make it a loss for the attacker.
    function test_InflationAttackIsUnprofitable() public {
        address attacker = makeAddr("attacker");
        _supply(attacker, 1);
        usdc.mint(attacker, 10_000e6);
        vm.prank(attacker);
        usdc.transfer(address(market), 10_000e6); // donation: not counted as supply

        uint256 victimShares = _supply(supplier, 1_000e6);
        assertGt(victimShares, 0);
        assertEq(market.supplyAssetsOf(supplier), 1_000e6, "victim keeps the full deposit");
        assertLe(market.supplyAssetsOf(attacker), 1, "attacker's donation is simply lost");
    }

    // ---------------------------------------------------------------- borrow side

    function test_BorrowAndRepayByAssets() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_000e6);
        assertEq(usdc.balanceOf(borrower), 1_000e6);
        assertEq(market.debtOf(borrower), 1_000e6);

        vm.startPrank(borrower);
        usdc.approve(address(market), 400e6);
        market.repay(400e6, 0, borrower);
        vm.stopPrank();
        assertEq(market.debtOf(borrower), 600e6);
    }

    function test_RepayOnBehalfOfAnotherUser() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_000e6);
        usdc.mint(supplier, 1_000e6);
        vm.startPrank(supplier);
        usdc.approve(address(market), 1_000e6);
        market.repay(0, market.borrowShares(borrower), borrower);
        vm.stopPrank();
        assertEq(market.debtOf(borrower), 0);
    }

    function test_RevertWhen_WithdrawCollateralBreaksMaxLtv() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_000e6); // 50%
        vm.startPrank(borrower);
        market.withdrawCollateral(0.375e18, borrower); // 1,000 / 1,250 = 80%, allowed
        vm.expectRevert(LendingMarket.InsufficientCollateral.selector);
        market.withdrawCollateral(1, borrower);
        vm.stopPrank();
    }

    // ---------------------------------------------------------------- interest

    function test_InterestCompoundsAndAccruesToSuppliers() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 8_000e6); // 80% utilisation: 4% a year
        vm.warp(block.timestamp + 365 days);
        market.accrueInterest();
        // e^0.04 - 1 = 4.0811%; the third-order expansion gives 4.0810667%.
        assertApproxEqRel(market.debtOf(borrower), 8_326_485_000, 0.0001e18);
        assertEq(market.totalSupplyAssets() - 10_000e6, market.totalBorrowAssets() - 8_000e6);
    }

    function test_NoInterestWithoutBorrows() public {
        _supply(supplier, 10_000e6);
        vm.warp(block.timestamp + 365 days);
        market.accrueInterest();
        assertEq(market.totalSupplyAssets(), 10_000e6);
    }

    // ---------------------------------------------------------------- liquidation

    function test_PartialLiquidation() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_600e6);
        oracle.setPrice(_priceFor(1_800)); // 88.9% LTV, above 86%

        (uint256 seized, uint256 repaid) = _liquidate(borrower, market.borrowShares(borrower) / 4);
        assertEq(repaid, 400e6);
        assertEq(seized, uint256(400e6) * 105 * 1e18 / 100 / 1_800e6, "400 USDC * 1.05 / $1,800");
        assertEq(market.debtOf(borrower), 1_200e6);
        assertEq(market.totalBadDebt(), 0);
    }

    function test_LiquidationCappedByCollateralRealizesBadDebt() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_600e6);
        oracle.setPrice(_priceFor(1_000)); // debt $1,600 against $1,000 of collateral

        uint256 supplyBefore = market.totalSupplyAssets();
        (uint256 seized, uint256 repaid) = _liquidate(borrower, market.borrowShares(borrower));

        assertEq(seized, 1e18, "all collateral");
        assertApproxEqAbs(repaid, uint256(1_000e6) * 100 / 105, 1, "what the collateral covers at the bonus");
        assertEq(market.collateral(borrower), 0);
        assertEq(market.borrowShares(borrower), 0, "remaining debt written off");

        uint256 badDebt = market.totalBadDebt();
        assertApproxEqAbs(badDebt, 1_600e6 - repaid, 1);
        assertEq(market.totalSupplyAssets(), supplyBefore - badDebt, "suppliers absorb the shortfall");
        assertEq(market.totalBorrowAssets(), 0, "the written-off debt leaves the borrow total");
        assertEq(market.totalBorrowShares(), 0);
    }

    function test_LiquidationRepayingMoreThanOwedIsCapped() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_600e6);
        oracle.setPrice(_priceFor(1_800)); // unhealthy, but collateral covers the debt plus bonus

        uint256 owedShares = market.borrowShares(borrower);
        (uint256 seized, uint256 repaid) = _liquidate(borrower, owedShares * 2);
        assertEq(repaid, 1_600e6, "only the debt is repaid");
        assertEq(seized, uint256(1_600e6) * 105 * 1e18 / 100 / 1_800e6);
        assertEq(market.borrowShares(borrower), 0);
        assertEq(market.totalBadDebt(), 0);
    }

    function test_RevertWhen_LiquidatingHealthyPosition() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 1e18);
        _borrow(borrower, 1_600e6);
        usdc.mint(liquidator, 1_600e6);
        vm.prank(liquidator);
        vm.expectRevert(LendingMarket.HealthyPosition.selector);
        market.liquidate(borrower, 1);
    }

    // ---------------------------------------------------------------- oracle down

    /// The "Oracle failure behaviour" table in LENDING_CORE.md, row by row.
    function test_FrozenOracleStopsOnlyPriceDependentActions() public {
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 2e18);
        _borrow(borrower, 1_000e6);
        address idle = makeAddr("idle");
        _supplyCollateral(idle, 1e18);

        oracle.freeze(true);
        bytes memory stale = abi.encodeWithSelector(StalePrice.selector, address(oracle), 0, 0);

        // Open: supply, withdraw supply, add collateral, repay, withdraw collateral without debt.
        _supply(makeAddr("lender"), 100e6);
        vm.prank(supplier);
        market.withdraw(100e6, 0, supplier);
        _supplyCollateral(borrower, 1e18);
        vm.startPrank(borrower);
        usdc.approve(address(market), 100e6);
        market.repay(100e6, 0, borrower);
        vm.stopPrank();
        vm.prank(idle);
        market.withdrawCollateral(1e18, idle);

        // Stopped: borrow, withdraw collateral with debt, liquidate.
        vm.startPrank(borrower);
        vm.expectRevert(stale);
        market.borrow(1, borrower);
        vm.expectRevert(stale);
        market.withdrawCollateral(1, borrower);
        vm.stopPrank();
        vm.prank(liquidator);
        vm.expectRevert(stale);
        market.liquidate(borrower, 1);
    }

    // ---------------------------------------------------------------- fuzz

    function testFuzz_SupplyWithdrawNeverReturnsMore(uint256 first, uint256 second) public {
        first = bound(first, 1, 1e15);
        second = bound(second, 1, 1e15);
        _supply(supplier, first);
        address other = makeAddr("other");
        _supply(other, second);
        uint256 shares = market.supplyShares(other);
        vm.prank(other);
        (uint256 out,) = market.withdraw(0, shares, other);
        assertLe(out, second);
        assertGe(out + 1, second, "loses at most 1 unit to rounding");
    }

    function testFuzz_MaxBorrowIsNeverLiquidatable(uint256 collateralAmount, uint256 usdcPerWeth) public {
        collateralAmount = bound(collateralAmount, 1e12, 1_000e18);
        usdcPerWeth = bound(usdcPerWeth, 1, 1_000_000);
        oracle.setPrice(_priceFor(usdcPerWeth));
        _supply(supplier, 1e30);
        _supplyCollateral(borrower, collateralAmount);

        uint256 maxBorrow = collateralAmount * usdcPerWeth * 1e6 / 1e18 * 8 / 10;
        vm.assume(maxBorrow > 0);
        _borrow(borrower, maxBorrow);
        assertTrue(market.isHealthy(borrower));
        vm.prank(liquidator);
        vm.expectRevert(LendingMarket.HealthyPosition.selector);
        market.liquidate(borrower, 1);
    }

    function testFuzz_RepayAllClearsDebt(uint256 borrowAmount, uint256 elapsed) public {
        borrowAmount = bound(borrowAmount, 1, 8_000e6);
        elapsed = bound(elapsed, 0, 5 * 365 days);
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, borrowAmount);
        vm.warp(block.timestamp + elapsed);
        uint256 paid = _repayAll(borrower);
        assertGe(paid, borrowAmount);
        assertEq(market.borrowShares(borrower), 0);
        assertEq(market.debtOf(borrower), 0);
        assertGe(usdc.balanceOf(address(market)), market.totalSupplyAssets() - market.totalBorrowAssets());
    }
}
