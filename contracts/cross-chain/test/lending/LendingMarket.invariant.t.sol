// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {LendingMarket} from "cross-chain/lending/LendingMarket.sol";
import {LendingMarketBase, TestOracle, TestToken} from "./LendingMarketBase.sol";

/// @notice Drives the market through every state-changing path, across several actors, while
///         moving time and the oracle price. Records violations of properties that can only be
///         checked at the moment of a call (liquidation vs health, share price).
contract MarketHandler is Test {
    LendingMarket internal market;
    TestOracle internal oracle;
    TestToken internal usdc;
    TestToken internal weth;
    address internal liquidator = makeAddr("handlerLiquidator");

    address[] public actors;

    uint256 public ghostSupplied;
    uint256 public ghostWithdrawn;
    mapping(address => uint256) public suppliedBy;
    mapping(address => uint256) public withdrawnBy;
    uint256 public ghostInterest;
    uint256 public calls;
    uint256 public liquidations;
    uint256 public badDebtEvents;

    uint256 public healthyLiquidated;
    uint256 public unhealthyNotLiquidatable;
    uint256 public sharePriceDrops;

    uint256 internal usdcPerWeth = 2_000;

    constructor(LendingMarket market_, TestOracle oracle_, TestToken usdc_, TestToken weth_) {
        market = market_;
        oracle = oracle_;
        usdc = usdc_;
        weth = weth_;
        for (uint256 i; i < 4; i++) {
            actors.push(makeAddr(string.concat("actor", vm.toString(i))));
        }
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    modifier tracked() {
        calls++;
        uint256 supplyBefore = market.totalSupplyAssets();
        market.accrueInterest();
        ghostInterest += market.totalSupplyAssets() - supplyBefore;

        uint256 assetsBefore = market.totalSupplyAssets();
        uint256 sharesBefore = market.totalSupplyShares();
        uint256 badDebtBefore = market.totalBadDebt();
        _;
        // Share price (assets + 1) / (shares + 1e6) must not fall unless bad debt was realised.
        uint256 lhs = (market.totalSupplyAssets() + 1) * (sharesBefore + 1e6);
        uint256 rhs = (assetsBefore + 1) * (market.totalSupplyShares() + 1e6);
        if (lhs < rhs && market.totalBadDebt() == badDebtBefore) sharePriceDrops++;
        if (market.totalBadDebt() > badDebtBefore) badDebtEvents++;
    }

    function _actor(uint256 seed) internal view returns (address) {
        return actors[seed % actors.length];
    }

    // ---------------------------------------------------------------- actions

    function supply(uint256 seed, uint256 assets) external tracked {
        address a = _actor(seed);
        assets = bound(assets, 1e6, 1_000_000e6);
        usdc.mint(a, assets);
        vm.startPrank(a);
        usdc.approve(address(market), assets);
        market.supply(assets, a);
        vm.stopPrank();
        ghostSupplied += assets;
        suppliedBy[a] += assets;
    }

    function withdraw(uint256 seed, uint256 pct) external tracked {
        address a = _actor(seed);
        uint256 shares = market.supplyShares(a) * bound(pct, 1, 100) / 100;
        if (shares == 0) return;
        vm.prank(a);
        try market.withdraw(0, shares, a) returns (uint256 assets, uint256) {
            ghostWithdrawn += assets;
            withdrawnBy[a] += assets;
        } catch (bytes memory reason) {
            assertEq(bytes4(reason), LendingMarket.InsufficientLiquidity.selector, "withdraw: unexpected revert");
        }
    }

    function supplyCollateral(uint256 seed, uint256 assets) external tracked {
        address a = _actor(seed);
        assets = bound(assets, 1e15, 500e18);
        weth.mint(a, assets);
        vm.startPrank(a);
        weth.approve(address(market), assets);
        market.supplyCollateral(assets, a);
        vm.stopPrank();
    }

    function withdrawCollateral(uint256 seed, uint256 pct) external tracked {
        address a = _actor(seed);
        uint256 assets = market.collateral(a) * bound(pct, 1, 100) / 100;
        if (assets == 0) return;
        vm.prank(a);
        try market.withdrawCollateral(assets, a) {}
        catch (bytes memory reason) {
            assertEq(bytes4(reason), LendingMarket.InsufficientCollateral.selector, "withdrawCollateral: unexpected");
        }
    }

    /// Borrows a share of the actor's remaining capacity, so positions reach the borrow limit.
    function borrow(uint256 seed, uint256 pct) external tracked {
        address a = _actor(seed);
        uint256 capacity = market.collateral(a) * usdcPerWeth * 1e6 / 1e18 * 8 / 10;
        uint256 debt = market.debtOf(a);
        if (capacity <= debt) return;
        uint256 assets = (capacity - debt) * bound(pct, 1, 100) / 100;
        if (assets == 0) return;
        vm.prank(a);
        try market.borrow(assets, a) {}
        catch (bytes memory reason) {
            bytes4 sel = bytes4(reason);
            assertTrue(
                sel == LendingMarket.InsufficientCollateral.selector
                    || sel == LendingMarket.InsufficientLiquidity.selector,
                "borrow: unexpected revert"
            );
        }
    }

    function repay(uint256 seed, uint256 pct) external tracked {
        address a = _actor(seed);
        uint256 shares = market.borrowShares(a) * bound(pct, 1, 100) / 100;
        if (shares == 0) return;
        usdc.mint(a, market.debtOf(a) + 1);
        vm.startPrank(a);
        usdc.approve(address(market), type(uint256).max);
        market.repay(0, shares, a);
        vm.stopPrank();
    }

    function liquidate(uint256 seed, uint256 pct) external tracked {
        address target = _actor(seed);
        uint256 shares = market.borrowShares(target) * bound(pct, 1, 100) / 100;
        if (market.borrowShares(target) == 0) return;
        if (shares == 0) shares = 1;
        bool healthy = market.isHealthy(target);

        usdc.mint(liquidator, market.debtOf(target) + 1);
        vm.startPrank(liquidator);
        usdc.approve(address(market), type(uint256).max);
        try market.liquidate(target, shares) {
            if (healthy) healthyLiquidated++;
            else liquidations++;
        } catch {
            if (!healthy) unhealthyNotLiquidatable++;
        }
        vm.stopPrank();
    }

    function warp(uint256 seconds_) external tracked {
        vm.warp(block.timestamp + bound(seconds_, 1, 30 days));
    }

    function movePrice(uint256 pct) external tracked {
        usdcPerWeth = usdcPerWeth * bound(pct, 50, 130) / 100;
        if (usdcPerWeth < 100) usdcPerWeth = 100;
        if (usdcPerWeth > 100_000) usdcPerWeth = 100_000;
        oracle.setPrice(usdcPerWeth * 1e6 * 1e36 / 1e18);
    }
}

/// @notice Stateful invariants of the lending market. Each one is shown to fail when the
///         matching bug is injected; the self-audit of the original vault lists the mutants.
/// @dev fail-on-revert is on: the handler catches every expected revert and asserts its
///      selector, so any other revert, or a failed assertion inside the handler, fails the run.
/// forge-config: default.invariant.fail-on-revert = true
/// forge-config: nightly.invariant.fail-on-revert = true
contract LendingMarketInvariantTest is StdInvariant, LendingMarketBase {
    MarketHandler internal handler;

    function setUp() public override {
        super.setUp();
        handler = new MarketHandler(market, oracle, usdc, weth);
        targetContract(address(handler));
        bytes4[] memory selectors = new bytes4[](9);
        selectors[0] = MarketHandler.supply.selector;
        selectors[1] = MarketHandler.withdraw.selector;
        selectors[2] = MarketHandler.supplyCollateral.selector;
        selectors[3] = MarketHandler.withdrawCollateral.selector;
        selectors[4] = MarketHandler.borrow.selector;
        selectors[5] = MarketHandler.repay.selector;
        selectors[6] = MarketHandler.liquidate.selector;
        selectors[7] = MarketHandler.warp.selector;
        selectors[8] = MarketHandler.movePrice.selector;
        targetSelector(FuzzSelector({addr: address(handler), selectors: selectors}));
    }

    /// What suppliers are owed equals cash plus outstanding debt (bad debt is already deducted
    /// from both), up to rounding dust that only ever favours the market.
    function invariant_SupplyIsCashPlusDebt() public view {
        uint256 cash = usdc.balanceOf(address(market));
        uint256 backing = cash + market.totalBorrowAssets();
        assertGe(backing, market.totalSupplyAssets(), "suppliers are owed more than cash plus debt");
        assertLe(backing - market.totalSupplyAssets(), 2 * handler.calls() + 2, "dust beyond rounding");
    }

    function invariant_ShareSumsMatchTotals() public view {
        uint256 supplySum;
        uint256 borrowSum;
        for (uint256 i; i < handler.actorCount(); i++) {
            address a = handler.actors(i);
            supplySum += market.supplyShares(a);
            borrowSum += market.borrowShares(a);
        }
        assertEq(supplySum, market.totalSupplyShares(), "supply shares");
        assertEq(borrowSum, market.totalBorrowShares(), "borrow shares");
    }

    function invariant_CollateralIsHeldInFull() public view {
        uint256 sum;
        for (uint256 i; i < handler.actorCount(); i++) {
            sum += market.collateral(handler.actors(i));
        }
        assertEq(weth.balanceOf(address(market)), sum, "collateral is never lent out");
    }

    function invariant_OnlyUnhealthyPositionsAreLiquidated() public view {
        assertEq(handler.healthyLiquidated(), 0, "a healthy position was liquidated");
        assertEq(handler.unhealthyNotLiquidatable(), 0, "an unhealthy position could not be liquidated");
    }

    /// No actor takes out more than they put in plus all interest the market ever earned, plus
    /// rounding dust: shares round in the market's favour, and that dust accrues to holders.
    function invariant_WithdrawalsBoundedBySupplyPlusInterest() public view {
        assertLe(handler.ghostWithdrawn(), handler.ghostSupplied() + handler.ghostInterest());
        for (uint256 i; i < handler.actorCount(); i++) {
            address a = handler.actors(i);
            assertLe(
                handler.withdrawnBy(a),
                handler.suppliedBy(a) + handler.ghostInterest() + handler.calls(),
                "actor over-withdrew"
            );
        }
    }

    function invariant_SharePriceOnlyFallsThroughBadDebt() public view {
        assertEq(handler.sharePriceDrops(), 0, "share price fell without recorded bad debt");
    }

    function invariant_DebtNeverExceedsSupply() public view {
        assertLe(market.totalBorrowAssets(), market.totalSupplyAssets());
    }

    /// Logged once per run so the depth of exploration is visible in CI output.
    function afterInvariant() external view {
        assertGe(handler.calls(), 1);
    }
}
