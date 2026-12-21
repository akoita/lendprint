// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {LendingMarket} from "cross-chain/lending/LendingMarket.sol";
import {KinkRateModel} from "cross-chain/lending/KinkRateModel.sol";
import {IOracle, StalePrice} from "cross-chain/lending/oracles/IOracle.sol";

/// @notice ERC-20 with configurable decimals and an open mint, for tests only.
contract TestToken is ERC20 {
    uint8 internal immutable _decimals;

    constructor(string memory symbol, uint8 decimals_) ERC20(symbol, symbol) {
        _decimals = decimals_;
    }

    function decimals() public view override returns (uint8) {
        return _decimals;
    }

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }
}

/// @notice Settable IOracle test double. `freeze()` makes it revert like a stale feed, so tests
///         can check what the market does while no price can be trusted.
contract TestOracle is IOracle {
    uint256 public storedPrice;
    bool public frozen;

    function setPrice(uint256 p) external {
        storedPrice = p;
    }

    function freeze(bool f) external {
        frozen = f;
    }

    function price() external view returns (uint256) {
        if (frozen) revert StalePrice(address(this), 0, 0);
        return storedPrice;
    }
}

/// @notice Shared setup: a WETH (18 decimals) collateral / USDC (6 decimals) loan market.
abstract contract LendingMarketBase is Test {
    uint256 internal constant WAD = 1e18;
    /// 1 WETH = 2,000 USDC, as loan units per collateral unit scaled by 1e36.
    uint256 internal constant PRICE_2000 = 2_000e6 * 1e36 / 1e18;

    LendingMarket internal market;
    KinkRateModel internal rateModel;
    TestOracle internal oracle;
    TestToken internal weth;
    TestToken internal usdc;

    address internal supplier = makeAddr("supplier");
    address internal borrower = makeAddr("borrower");
    address internal liquidator = makeAddr("liquidator");

    function setUp() public virtual {
        vm.warp(1_700_000_000);
        weth = new TestToken("WETH", 18);
        usdc = new TestToken("USDC", 6);
        oracle = new TestOracle();
        oracle.setPrice(PRICE_2000);
        // 0% base, +4% up to 80% utilisation, +60% from 80% to 100%.
        rateModel = new KinkRateModel(0, 0.04e18, 0.6e18, 0.8e18);
        market = new LendingMarket(_params(0.8e18, 0.86e18, 1.05e18));
    }

    function _params(uint256 maxLtv, uint256 liquidationLtv, uint256 incentive)
        internal
        view
        returns (LendingMarket.Params memory)
    {
        return LendingMarket.Params({
            loanToken: IERC20(address(usdc)),
            collateralToken: IERC20(address(weth)),
            oracle: oracle,
            rateModel: rateModel,
            maxLtv: maxLtv,
            liquidationLtv: liquidationLtv,
            liquidationIncentive: incentive
        });
    }

    function _supply(address who, uint256 assets) internal returns (uint256 shares) {
        usdc.mint(who, assets);
        vm.startPrank(who);
        usdc.approve(address(market), assets);
        shares = market.supply(assets, who);
        vm.stopPrank();
    }

    function _supplyCollateral(address who, uint256 assets) internal {
        weth.mint(who, assets);
        vm.startPrank(who);
        weth.approve(address(market), assets);
        market.supplyCollateral(assets, who);
        vm.stopPrank();
    }

    function _borrow(address who, uint256 assets) internal {
        vm.prank(who);
        market.borrow(assets, who);
    }

    /// @dev Repay all of `who`'s debt by shares, minting the tokens needed.
    function _repayAll(address who) internal returns (uint256 assets) {
        market.accrueInterest();
        uint256 owed = market.debtOf(who);
        usdc.mint(who, owed);
        vm.startPrank(who);
        usdc.approve(address(market), owed);
        (assets,) = market.repay(0, market.borrowShares(who), who);
        vm.stopPrank();
    }

    function _liquidate(address who, uint256 shares) internal returns (uint256 seized, uint256 repaid) {
        usdc.mint(liquidator, 10_000_000e6);
        vm.startPrank(liquidator);
        usdc.approve(address(market), type(uint256).max);
        (seized, repaid) = market.liquidate(who, shares);
        vm.stopPrank();
    }

    /// @dev USDC price of 1 WETH -> oracle price.
    function _priceFor(uint256 usdcPerWeth) internal pure returns (uint256) {
        return usdcPerWeth * 1e6 * 1e36 / 1e18;
    }
}
