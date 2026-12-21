// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {LendingMarketBase} from "./LendingMarketBase.sol";

/// @title Rounding direction at every share conversion in LendingMarket
/// @notice Each test puts the market in a state where rounding up and rounding down give
///         different results, then asserts the exact value the market must produce. Flipping
///         the rounding direction at that call site moves the result by 1 and fails the test.
///         The expected values are computed here with `Math.mulDiv`, not with `SharesMath`, so
///         the tests do not share code with what they check.
contract RoundingDirectionTest is LendingMarketBase {
    uint256 internal constant VIRTUAL_SHARES = 1e6;
    uint256 internal constant VIRTUAL_ASSETS = 1;
    uint256 internal constant ORACLE_SCALE = 1e36;

    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");

    /// @dev A year of interest at 50% utilisation, so neither share price is a round number.
    function setUp() public override {
        super.setUp();
        _supply(supplier, 10_000e6);
        _supplyCollateral(borrower, 10e18);
        _borrow(borrower, 5_000e6);
        vm.warp(block.timestamp + 365 days);
        market.accrueInterest();
        assertGt(market.totalBorrowAssets(), 5_000e6, "interest accrued");
    }

    // ------------------------------------------------------------------ helpers

    function _supplyToShares(uint256 assets, bool up) internal view returns (uint256) {
        return
            _mulDiv(
                assets, market.totalSupplyShares() + VIRTUAL_SHARES, market.totalSupplyAssets() + VIRTUAL_ASSETS, up
            );
    }

    function _supplyToAssets(uint256 shares, bool up) internal view returns (uint256) {
        return
            _mulDiv(
                shares, market.totalSupplyAssets() + VIRTUAL_ASSETS, market.totalSupplyShares() + VIRTUAL_SHARES, up
            );
    }

    function _borrowToShares(uint256 assets, bool up) internal view returns (uint256) {
        return
            _mulDiv(
                assets, market.totalBorrowShares() + VIRTUAL_SHARES, market.totalBorrowAssets() + VIRTUAL_ASSETS, up
            );
    }

    function _borrowToAssets(uint256 shares, bool up) internal view returns (uint256) {
        return
            _mulDiv(
                shares, market.totalBorrowAssets() + VIRTUAL_ASSETS, market.totalBorrowShares() + VIRTUAL_SHARES, up
            );
    }

    function _mulDiv(uint256 x, uint256 y, uint256 d, bool up) internal pure returns (uint256) {
        return Math.mulDiv(x, y, d, up ? Math.Rounding.Ceil : Math.Rounding.Floor);
    }

    /// @dev First amount at or above `from` whose supply-share conversion is inexact.
    function _inexactSupplyAssets(uint256 from) internal view returns (uint256 a) {
        for (a = from; _supplyToShares(a, true) == _supplyToShares(a, false); a++) {}
    }

    function _inexactSupplyShares(uint256 from) internal view returns (uint256 s) {
        for (s = from; _supplyToAssets(s, true) == _supplyToAssets(s, false); s++) {}
    }

    function _inexactBorrowAssets(uint256 from) internal view returns (uint256 a) {
        for (a = from; _borrowToShares(a, true) == _borrowToShares(a, false); a++) {}
    }

    function _inexactBorrowShares(uint256 from) internal view returns (uint256 s) {
        for (s = from; _borrowToAssets(s, true) == _borrowToAssets(s, false); s++) {}
    }

    function _fund(address who, uint256 assets) internal {
        usdc.mint(who, assets);
        vm.prank(who);
        usdc.approve(address(market), assets);
    }

    /// @dev Bob borrows `assets` against 1 WETH. Returns his borrow shares.
    function _bobBorrows(uint256 assets) internal returns (uint256 shares) {
        _supplyCollateral(bob, 1e18);
        vm.prank(bob);
        shares = market.borrow(assets, bob);
    }

    /// @dev Oracle price at which 1 WETH of collateral allows exactly `maxDebt` at `ltv`, or 0.
    function _priceForMaxDebt(uint256 maxDebt, uint256 ltv) internal pure returns (uint256) {
        // maxDebt = floor(floor(1e18 * p / 1e36) * ltv / WAD); with p = V * 1e18 the inner term is V.
        uint256 v = Math.mulDiv(maxDebt, WAD, ltv);
        for (uint256 i = 0; i < 4; i++) {
            if (Math.mulDiv(v + i, ltv, WAD) == maxDebt) return (v + i) * 1e18;
        }
        return 0;
    }

    // ------------------------------------------------------------------ supply side

    /// supply: shares minted round down.
    function test_SupplyMintsSharesRoundedDown() public {
        uint256 assets = _inexactSupplyAssets(1_000e6);
        uint256 expected = _supplyToShares(assets, false);
        assertEq(_supply(alice, assets), expected);
        assertEq(market.supplyShares(alice), expected);
    }

    /// withdraw by assets: shares burned round up.
    function test_WithdrawByAssetsBurnsSharesRoundedUp() public {
        uint256 assets = _inexactSupplyAssets(1_000e6);
        uint256 expected = _supplyToShares(assets, true);
        uint256 before = market.supplyShares(supplier);
        vm.prank(supplier);
        (, uint256 burned) = market.withdraw(assets, 0, supplier);
        assertEq(burned, expected);
        assertEq(before - market.supplyShares(supplier), expected);
    }

    /// withdraw by shares: assets paid out round down.
    function test_WithdrawBySharesPaysAssetsRoundedDown() public {
        uint256 shares = _inexactSupplyShares(1e15);
        uint256 expected = _supplyToAssets(shares, false);
        vm.prank(supplier);
        (uint256 paid,) = market.withdraw(0, shares, supplier);
        assertEq(paid, expected);
        assertEq(usdc.balanceOf(supplier), expected);
    }

    /// supplyAssetsOf: a supplier's claim rounds down.
    function test_SupplyAssetsOfRoundsDown() public view {
        uint256 shares = market.supplyShares(supplier);
        assertTrue(_supplyToAssets(shares, true) != _supplyToAssets(shares, false), "inexact");
        assertEq(market.supplyAssetsOf(supplier), _supplyToAssets(shares, false));
    }

    // ------------------------------------------------------------------ borrow side

    /// borrow: shares added round up.
    function test_BorrowAddsSharesRoundedUp() public {
        uint256 assets = _inexactBorrowAssets(500e6);
        uint256 expected = _borrowToShares(assets, true);
        assertEq(_bobBorrows(assets), expected);
        assertEq(market.borrowShares(bob), expected);
    }

    /// repay by assets: shares burned round down.
    function test_RepayByAssetsBurnsSharesRoundedDown() public {
        uint256 assets = _inexactBorrowAssets(1_000e6);
        uint256 expected = _borrowToShares(assets, false);
        uint256 before = market.borrowShares(borrower);
        _fund(borrower, assets);
        vm.prank(borrower);
        (, uint256 burned) = market.repay(assets, 0, borrower);
        assertEq(burned, expected);
        assertEq(before - market.borrowShares(borrower), expected);
    }

    /// repay by shares: assets charged round up.
    function test_RepayBySharesChargesAssetsRoundedUp() public {
        uint256 shares = _inexactBorrowShares(1e15);
        uint256 expected = _borrowToAssets(shares, true);
        _fund(borrower, expected);
        vm.prank(borrower);
        (uint256 charged,) = market.repay(0, shares, borrower);
        assertEq(charged, expected);
        assertEq(usdc.balanceOf(borrower), 5_000e6, "only the borrowed tokens are left");
    }

    /// debtOf: a borrower's debt rounds up.
    function test_DebtOfRoundsUp() public view {
        uint256 shares = market.borrowShares(borrower);
        assertTrue(_borrowToAssets(shares, true) != _borrowToAssets(shares, false), "inexact");
        assertEq(market.debtOf(borrower), _borrowToAssets(shares, true));
    }

    /// Health check: debt rounds up, so a position whose rounded-down debt sits exactly at the
    /// limit is already unhealthy.
    function test_HealthCheckRoundsDebtUp() public {
        uint256 shares = _bobBorrows(_inexactBorrowAssets(1_000e6));
        uint256 debtUp = _borrowToAssets(shares, true);
        uint256 debtDown = _borrowToAssets(shares, false);
        assertEq(debtUp, debtDown + 1, "inexact debt");

        uint256 ltv = market.liquidationLtv();
        uint256 atFloor = _priceForMaxDebt(debtDown, ltv);
        uint256 atCeil = _priceForMaxDebt(debtUp, ltv);
        assertGt(atFloor, 0, "price found for floor");
        assertGt(atCeil, 0, "price found for ceil");

        oracle.setPrice(atFloor);
        assertFalse(market.isHealthy(bob), "rounded-up debt exceeds the limit");
        oracle.setPrice(atCeil);
        assertTrue(market.isHealthy(bob), "rounded-up debt fits the limit");
    }

    // ------------------------------------------------------------------ liquidation

    /// liquidate: the liquidator pays the repaid shares' assets rounded up.
    function test_LiquidationChargesRepaidAssetsRoundedUp() public {
        oracle.setPrice(_priceFor(550)); // 5,500 USDC of collateral against ~5,100 debt: unhealthy
        market.accrueInterest();
        uint256 shares = _inexactBorrowShares(1e15);
        uint256 expected = _borrowToAssets(shares, true);
        (, uint256 repaid) = _liquidate(borrower, shares);
        assertEq(repaid, expected);
    }

    /// Collateral too small for the bonus: the covered amount converts to shares rounded down,
    /// those shares back to assets rounded up, and the leftover debt is written off rounded up.
    function test_CappedLiquidationAndBadDebtRoundInMarketsFavour() public {
        // Alice supplies more so bad debt stays below totalBorrowAssets and the `min` never binds.
        _supply(alice, 50_000e6);
        uint256 incentive = market.liquidationIncentive();

        // Scan prices for one where all three conversions are inexact.
        uint256 price;
        uint256 coveredShares;
        uint256 expectedRepaid;
        uint256 expectedBadDebt;
        for (uint256 usdcPerWeth = 300; usdcPerWeth < 400; usdcPerWeth++) {
            uint256 p = _priceFor(usdcPerWeth) + 7; // the +7 keeps the products off round numbers
            uint256 covered = Math.mulDiv(Math.mulDiv(10e18, p, ORACLE_SCALE), WAD, incentive);
            if (_borrowToShares(covered, true) == _borrowToShares(covered, false)) continue;
            uint256 s = _borrowToShares(covered, false);
            if (_borrowToAssets(s, true) == _borrowToAssets(s, false)) continue;
            uint256 repaidAssets = _borrowToAssets(s, true);
            uint256 left = market.borrowShares(borrower) - s;
            uint256 leftAssetsUp = Math.mulDiv(
                left,
                market.totalBorrowAssets() - repaidAssets + VIRTUAL_ASSETS,
                market.totalBorrowShares() - s + VIRTUAL_SHARES,
                Math.Rounding.Ceil
            );
            uint256 leftAssetsDown = Math.mulDiv(
                left,
                market.totalBorrowAssets() - repaidAssets + VIRTUAL_ASSETS,
                market.totalBorrowShares() - s + VIRTUAL_SHARES
            );
            if (leftAssetsUp == leftAssetsDown) continue;
            (price, coveredShares, expectedRepaid, expectedBadDebt) = (p, s, repaidAssets, leftAssetsUp);
            break;
        }
        assertGt(price, 0, "found a price with inexact conversions");

        oracle.setPrice(price);
        uint256 sharesBefore = market.borrowShares(borrower);
        (uint256 seized, uint256 repaid) = _liquidate(borrower, sharesBefore);

        assertEq(seized, 10e18, "all collateral seized");
        assertEq(repaid, expectedRepaid, "repaid assets rounded up");
        assertEq(market.borrowShares(borrower), 0, "leftover debt written off");
        assertEq(market.totalBadDebt(), expectedBadDebt, "bad debt rounded up");
        assertGt(coveredShares, 0);
    }
}
