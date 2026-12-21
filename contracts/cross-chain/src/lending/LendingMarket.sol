// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ReentrancyGuardTransient} from "@openzeppelin/contracts/utils/ReentrancyGuardTransient.sol";
import {IOracle} from "./oracles/IOracle.sol";
import {IRateModel} from "./IRateModel.sol";
import {SharesMath} from "./SharesMath.sol";

/// @title LendingMarket
/// @notice One isolated lending market: one collateral token, one loan token, one oracle, one
///         rate model, fixed risk parameters. Suppliers lend the loan token and earn the interest
///         borrowers pay; borrowers post the collateral token. Nothing here is upgradeable and
///         there is no admin. See docs/02_Architecture/architecture/LENDING_CORE.md.
/// @dev Accounting:
///      - Supply and debt are both tracked in shares. Interest accrues by raising
///        `totalBorrowAssets` and `totalSupplyAssets` by the same amount, so every borrow share
///        owes more and every supply share is worth more. No per-user loops.
///      - Debt is in loan-token units. Prices are read only when a check needs them.
///      - Borrowing and withdrawing collateral are limited by `maxLtv`; liquidation starts above
///        `liquidationLtv`, which is strictly higher.
///      - Collateral is never lent out. Only supplied loan tokens are borrowed.
///      - Rounding always favours the market; virtual shares stop share-inflation attacks.
contract LendingMarket is ReentrancyGuardTransient {
    using SafeERC20 for IERC20;
    using SharesMath for uint256;

    uint256 internal constant WAD = 1e18;
    uint256 internal constant ORACLE_SCALE = 1e36;

    /// @notice Market configuration, fixed at deployment.
    /// @param maxLtv Highest debt/collateral value at which a borrow or collateral withdrawal is allowed (1e18 = 100%).
    /// @param liquidationLtv Debt/collateral value above which a position can be liquidated. Must exceed `maxLtv`.
    /// @param liquidationIncentive Collateral value a liquidator receives per unit of debt repaid (1.05e18 = 5% bonus).
    struct Params {
        IERC20 loanToken;
        IERC20 collateralToken;
        IOracle oracle;
        IRateModel rateModel;
        uint256 maxLtv;
        uint256 liquidationLtv;
        uint256 liquidationIncentive;
    }

    IERC20 public immutable loanToken;
    IERC20 public immutable collateralToken;
    IOracle public immutable oracle;
    IRateModel public immutable rateModel;
    uint256 public immutable maxLtv;
    uint256 public immutable liquidationLtv;
    uint256 public immutable liquidationIncentive;

    uint256 public totalSupplyAssets;
    uint256 public totalSupplyShares;
    uint256 public totalBorrowAssets;
    uint256 public totalBorrowShares;
    uint256 public lastAccrual;
    /// @notice Loan-token debt written off so far and charged to suppliers.
    uint256 public totalBadDebt;

    mapping(address => uint256) public supplyShares;
    mapping(address => uint256) public borrowShares;
    mapping(address => uint256) public collateral;

    event Supply(address indexed caller, address indexed onBehalf, uint256 assets, uint256 shares);
    event Withdraw(address indexed owner, address indexed receiver, uint256 assets, uint256 shares);
    event SupplyCollateral(address indexed caller, address indexed onBehalf, uint256 assets);
    event WithdrawCollateral(address indexed owner, address indexed receiver, uint256 assets);
    event Borrow(address indexed borrower, address indexed receiver, uint256 assets, uint256 shares);
    event Repay(address indexed caller, address indexed onBehalf, uint256 assets, uint256 shares);
    event Liquidate(
        address indexed liquidator,
        address indexed borrower,
        uint256 repaidAssets,
        uint256 repaidShares,
        uint256 seizedCollateral
    );
    event BadDebt(address indexed borrower, uint256 assets, uint256 shares);
    event AccrueInterest(uint256 ratePerSecond, uint256 interest);

    error InvalidParams();
    error ZeroAmount();
    error ZeroAddress();
    error InconsistentInput();
    error InsufficientLiquidity();
    error InsufficientCollateral();
    error HealthyPosition();

    constructor(Params memory p) {
        if (
            address(p.loanToken) == address(0) || address(p.collateralToken) == address(0)
                || p.loanToken == p.collateralToken || address(p.oracle) == address(0)
                || address(p.rateModel) == address(0)
        ) revert InvalidParams();
        // 0 < maxLtv < liquidationLtv < 1, and a liquidation at the threshold must not need more
        // collateral than the position holds (liquidationLtv * incentive < 1).
        if (p.maxLtv == 0 || p.maxLtv >= p.liquidationLtv || p.liquidationLtv >= WAD) revert InvalidParams();
        if (p.liquidationIncentive < WAD || Math.mulDiv(p.liquidationLtv, p.liquidationIncentive, WAD) >= WAD) {
            revert InvalidParams();
        }
        loanToken = p.loanToken;
        collateralToken = p.collateralToken;
        oracle = p.oracle;
        rateModel = p.rateModel;
        maxLtv = p.maxLtv;
        liquidationLtv = p.liquidationLtv;
        liquidationIncentive = p.liquidationIncentive;
        lastAccrual = block.timestamp;
    }

    // ------------------------------------------------------------------ supply side

    /// @notice Lend `assets` loan tokens; shares are credited to `onBehalf`.
    /// @return shares Supply shares minted, rounded down.
    function supply(uint256 assets, address onBehalf) external nonReentrant returns (uint256 shares) {
        if (assets == 0) revert ZeroAmount();
        if (onBehalf == address(0)) revert ZeroAddress();
        accrueInterest();
        shares = assets.toSharesDown(totalSupplyAssets, totalSupplyShares);
        if (shares == 0) revert ZeroAmount();

        supplyShares[onBehalf] += shares;
        totalSupplyShares += shares;
        totalSupplyAssets += assets;

        emit Supply(msg.sender, onBehalf, assets, shares);
        loanToken.safeTransferFrom(msg.sender, address(this), assets);
    }

    /// @notice Withdraw supplied loan tokens. Give exactly one of `assets` or `shares`.
    /// @dev Pass `shares = supplyShares(msg.sender)` to exit fully. Burns shares rounded up.
    function withdraw(uint256 assets, uint256 shares, address receiver)
        external
        nonReentrant
        returns (uint256, uint256)
    {
        if ((assets == 0) == (shares == 0)) revert InconsistentInput();
        if (receiver == address(0)) revert ZeroAddress();
        accrueInterest();
        if (assets > 0) shares = assets.toSharesUp(totalSupplyAssets, totalSupplyShares);
        else assets = shares.toAssetsDown(totalSupplyAssets, totalSupplyShares);

        supplyShares[msg.sender] -= shares;
        totalSupplyShares -= shares;
        totalSupplyAssets -= assets;
        if (totalBorrowAssets > totalSupplyAssets) revert InsufficientLiquidity();

        emit Withdraw(msg.sender, receiver, assets, shares);
        loanToken.safeTransfer(receiver, assets);
        return (assets, shares);
    }

    // ------------------------------------------------------------------ collateral

    /// @notice Post `assets` collateral tokens for `onBehalf`. Needs no price.
    function supplyCollateral(uint256 assets, address onBehalf) external nonReentrant {
        if (assets == 0) revert ZeroAmount();
        if (onBehalf == address(0)) revert ZeroAddress();
        collateral[onBehalf] += assets;
        emit SupplyCollateral(msg.sender, onBehalf, assets);
        collateralToken.safeTransferFrom(msg.sender, address(this), assets);
    }

    /// @notice Withdraw collateral. With open debt the position must stay within `maxLtv`,
    ///         which needs a price; without debt no price is read.
    function withdrawCollateral(uint256 assets, address receiver) external nonReentrant {
        if (assets == 0) revert ZeroAmount();
        if (receiver == address(0)) revert ZeroAddress();
        accrueInterest();
        collateral[msg.sender] -= assets;
        if (!_isHealthy(msg.sender, maxLtv)) revert InsufficientCollateral();
        emit WithdrawCollateral(msg.sender, receiver, assets);
        collateralToken.safeTransfer(receiver, assets);
    }

    // ------------------------------------------------------------------ borrow side

    /// @notice Borrow `assets` loan tokens against the caller's collateral, up to `maxLtv`.
    /// @return shares Borrow shares added, rounded up.
    function borrow(uint256 assets, address receiver) external nonReentrant returns (uint256 shares) {
        if (assets == 0) revert ZeroAmount();
        if (receiver == address(0)) revert ZeroAddress();
        accrueInterest();
        shares = assets.toSharesUp(totalBorrowAssets, totalBorrowShares);

        borrowShares[msg.sender] += shares;
        totalBorrowShares += shares;
        totalBorrowAssets += assets;
        if (totalBorrowAssets > totalSupplyAssets) revert InsufficientLiquidity();
        if (!_isHealthy(msg.sender, maxLtv)) revert InsufficientCollateral();

        emit Borrow(msg.sender, receiver, assets, shares);
        loanToken.safeTransfer(receiver, assets);
    }

    /// @notice Repay debt of `onBehalf`. Give exactly one of `assets` or `shares`. Needs no price.
    /// @dev Pass `shares = borrowShares(onBehalf)` to close a position fully. Paying by assets
    ///      burns shares rounded down; paying by shares charges assets rounded up.
    function repay(uint256 assets, uint256 shares, address onBehalf) external nonReentrant returns (uint256, uint256) {
        if ((assets == 0) == (shares == 0)) revert InconsistentInput();
        if (onBehalf == address(0)) revert ZeroAddress();
        accrueInterest();
        if (assets > 0) shares = assets.toSharesDown(totalBorrowAssets, totalBorrowShares);
        else assets = shares.toAssetsUp(totalBorrowAssets, totalBorrowShares);

        borrowShares[onBehalf] -= shares;
        totalBorrowShares -= shares;
        totalBorrowAssets = _floorSub(totalBorrowAssets, assets);

        emit Repay(msg.sender, onBehalf, assets, shares);
        loanToken.safeTransferFrom(msg.sender, address(this), assets);
        return (assets, shares);
    }

    // ------------------------------------------------------------------ liquidation

    /// @notice Repay up to `repaidShares` of an unhealthy borrower's debt and receive collateral
    ///         worth the repaid amount times `liquidationIncentive`. There is no close factor.
    /// @dev If the borrower's collateral cannot cover the bonus, the repayment shrinks to what the
    ///      collateral covers. A position left with debt and no collateral is written off as bad
    ///      debt, charged to suppliers through `totalSupplyAssets`.
    /// @return seized Collateral sent to the liquidator.
    /// @return repaidAssets Loan tokens taken from the liquidator.
    function liquidate(address borrower, uint256 repaidShares)
        external
        nonReentrant
        returns (uint256 seized, uint256 repaidAssets)
    {
        if (repaidShares == 0) revert ZeroAmount();
        accrueInterest();
        uint256 price = oracle.price();
        if (_isHealthyAt(borrower, liquidationLtv, price)) revert HealthyPosition();

        if (repaidShares > borrowShares[borrower]) repaidShares = borrowShares[borrower];
        repaidAssets = repaidShares.toAssetsUp(totalBorrowAssets, totalBorrowShares);
        // collateral = debt value * incentive / price, rounded down.
        seized = Math.mulDiv(Math.mulDiv(repaidAssets, liquidationIncentive, WAD), ORACLE_SCALE, price);
        uint256 available = collateral[borrower];
        if (seized > available) {
            seized = available;
            uint256 coveredAssets = Math.mulDiv(Math.mulDiv(available, price, ORACLE_SCALE), WAD, liquidationIncentive);
            repaidShares = coveredAssets.toSharesDown(totalBorrowAssets, totalBorrowShares);
            repaidAssets = repaidShares.toAssetsUp(totalBorrowAssets, totalBorrowShares);
        }

        borrowShares[borrower] -= repaidShares;
        totalBorrowShares -= repaidShares;
        totalBorrowAssets = _floorSub(totalBorrowAssets, repaidAssets);
        collateral[borrower] = available - seized;
        emit Liquidate(msg.sender, borrower, repaidAssets, repaidShares, seized);

        if (collateral[borrower] == 0 && borrowShares[borrower] > 0) _realizeBadDebt(borrower);

        loanToken.safeTransferFrom(msg.sender, address(this), repaidAssets);
        collateralToken.safeTransfer(msg.sender, seized);
    }

    // ------------------------------------------------------------------ interest

    /// @notice Accrue interest up to now. Every state-changing call does this first.
    function accrueInterest() public {
        uint256 elapsed = block.timestamp - lastAccrual;
        if (elapsed == 0) return;
        lastAccrual = block.timestamp;
        if (totalBorrowAssets == 0) return;

        uint256 rate = rateModel.borrowRate(totalSupplyAssets, totalBorrowAssets);
        uint256 interest = Math.mulDiv(totalBorrowAssets, _compound(rate * elapsed), WAD);
        totalBorrowAssets += interest;
        totalSupplyAssets += interest;
        emit AccrueInterest(rate, interest);
    }

    // ------------------------------------------------------------------ views

    /// @notice Loan tokens `user` can withdraw, at the last accrual, rounded down.
    function supplyAssetsOf(address user) external view returns (uint256) {
        return supplyShares[user].toAssetsDown(totalSupplyAssets, totalSupplyShares);
    }

    /// @notice Loan tokens `user` owes, at the last accrual, rounded up.
    function debtOf(address user) external view returns (uint256) {
        return borrowShares[user].toAssetsUp(totalBorrowAssets, totalBorrowShares);
    }

    /// @notice Whether `user` is within `liquidationLtv` at the current oracle price.
    ///         Reverts when the oracle does.
    function isHealthy(address user) external view returns (bool) {
        return _isHealthy(user, liquidationLtv);
    }

    // ------------------------------------------------------------------ internal

    function _isHealthy(address user, uint256 ltv) internal view returns (bool) {
        if (borrowShares[user] == 0) return true;
        return _isHealthyAt(user, ltv, oracle.price());
    }

    /// @dev debt (rounded up) <= collateral value * ltv (rounded down).
    function _isHealthyAt(address user, uint256 ltv, uint256 price) internal view returns (bool) {
        uint256 debt = borrowShares[user].toAssetsUp(totalBorrowAssets, totalBorrowShares);
        if (debt == 0) return true;
        uint256 maxDebt = Math.mulDiv(Math.mulDiv(collateral[user], price, ORACLE_SCALE), ltv, WAD);
        return debt <= maxDebt;
    }

    function _realizeBadDebt(address borrower) internal {
        uint256 shares = borrowShares[borrower];
        uint256 assets = Math.min(shares.toAssetsUp(totalBorrowAssets, totalBorrowShares), totalBorrowAssets);
        borrowShares[borrower] = 0;
        totalBorrowShares -= shares;
        totalBorrowAssets -= assets;
        totalSupplyAssets -= assets;
        totalBadDebt += assets;
        emit BadDebt(borrower, assets, shares);
    }

    /// @dev e^x - 1 by its third-order Taylor expansion, 1e18 scale. Accurate for the per-call
    ///      intervals of a live market; slightly under-charges after very long idle periods.
    // slither-disable-next-line divide-before-multiply (Taylor terms; reviewed in SLITHER_BASELINE.md)
    function _compound(uint256 x) internal pure returns (uint256) {
        uint256 second = x * x / (2 * WAD);
        uint256 third = second * x / (3 * WAD);
        return x + second + third;
    }

    function _floorSub(uint256 a, uint256 b) internal pure returns (uint256) {
        return a > b ? a - b : 0;
    }
}
