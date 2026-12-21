// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {LendingMarket} from "cross-chain/lending/LendingMarket.sol";
import {IOracle} from "cross-chain/lending/oracles/IOracle.sol";
import {IRateModel} from "cross-chain/lending/IRateModel.sol";

/// @notice The Halmos cheatcodes this specification uses.
interface SVM {
    function enableSymbolicStorage(address account) external;
}

interface VM {
    function prank(address sender) external;
    function assume(bool condition) external pure;
    function warp(uint256 timestamp) external;
}

/// @notice The smallest honest ERC-20: balances move or the call reverts. No allowances, so
///         the proofs do not depend on who approved whom.
contract SpecToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        return true;
    }
}

/// @notice Any price: the stored value is symbolic.
contract SpecOracle is IOracle {
    uint256 public price;

    function set(uint256 price_) external {
        price = price_;
    }
}

/// @notice Any rate model: the stored rate is symbolic.
contract SpecRateModel is IRateModel {
    uint256 public rate;

    function set(uint256 rate_) external {
        rate = rate_;
    }

    function borrowRate(uint256, uint256) external view returns (uint256) {
        return rate;
    }
}

/// @title LendingMarketSpec
/// @notice The lending market's specification, checked by Halmos from an arbitrary state.
/// @dev `check_` properties are proved; `open_` properties are stated and not proved, and
///      Halmos runs only the `check_` prefix. `summary_` properties are proved on the
///      proofs-only build (`FOUNDRY_PROFILE=proofs`), where `mulDiv` returns any value: they
///      hold whatever `mulDiv` computes, so they hold for the real one.
///      Each `check_` starts from symbolic storage of the market, its tokens, its oracle and
///      its rate model, assumes the invariant, makes one call, and asserts the invariant. A
///      property that holds for every call from every state that satisfies it holds forever.
///      See docs/02_Architecture/security/FORMAL_SPECIFICATION.md.
contract LendingMarketSpec {
    SVM internal constant svm = SVM(0xF3993A62377BCd56AE39D773740A5390411E8BC9);
    VM internal constant vm = VM(0x7109709ECfa91a80626fF3989D68f67F5b1DD12D);

    LendingMarket internal market;
    SpecToken internal loan;
    SpecToken internal coll;
    SpecOracle internal oracle;
    SpecRateModel internal rateModel;

    struct State {
        uint256 cash;
        uint256 supplyAssets;
        uint256 supplyShares;
        uint256 borrowAssets;
        uint256 borrowShares;
        uint256 badDebt;
        uint256 collateralHeld;
    }

    function setUp() public virtual {
        loan = new SpecToken();
        coll = new SpecToken();
        oracle = new SpecOracle();
        rateModel = new SpecRateModel();
        market = new LendingMarket(
            LendingMarket.Params({
                loanToken: IERC20(address(loan)),
                collateralToken: IERC20(address(coll)),
                oracle: oracle,
                rateModel: rateModel,
                maxLtv: 0.8e18,
                liquidationLtv: 0.86e18,
                liquidationIncentive: 1.05e18
            })
        );
    }

    /// @dev Overridden by the concrete witnesses, which start from a built state instead.
    function _anyState() internal virtual {
        svm.enableSymbolicStorage(address(market));
        svm.enableSymbolicStorage(address(loan));
        svm.enableSymbolicStorage(address(coll));
        svm.enableSymbolicStorage(address(oracle));
        svm.enableSymbolicStorage(address(rateModel));
    }

    function _state() internal view returns (State memory s) {
        s.cash = loan.balanceOf(address(market));
        s.supplyAssets = market.totalSupplyAssets();
        s.supplyShares = market.totalSupplyShares();
        s.borrowAssets = market.totalBorrowAssets();
        s.borrowShares = market.totalBorrowShares();
        s.badDebt = market.totalBadDebt();
        s.collateralHeld = coll.balanceOf(address(market));
    }

    /// @dev The invariant every proof assumes before the call and asserts after it.
    ///      Solvency: what suppliers are owed is covered by cash plus outstanding debt.
    ///      Utilisation: debt never exceeds supply.
    ///      Amounts stay under 2^128 so that `cash + debt` cannot overflow in the specification.
    function _invariant(State memory s) internal pure returns (bool) {
        return s.supplyAssets <= s.cash + s.borrowAssets && s.borrowAssets <= s.supplyAssets;
    }

    function _start() internal returns (State memory a) {
        _anyState();
        a = _state();
        vm.assume(a.cash < type(uint128).max && a.borrowAssets < type(uint128).max);
        vm.assume(_invariant(a));
    }

    /// @dev Interest already accrued: `accrueInterest` is proved on its own.
    function _noTimePassed() internal view {
        vm.assume(market.lastAccrual() == block.timestamp);
    }

    // ------------------------------------------------ one proof per entry point

    function check_supply(address caller, uint256 assets, address onBehalf) public {
        State memory a = _start();
        _noTimePassed();
        vm.assume(caller != address(market));
        uint256 sharesBefore = market.supplyShares(onBehalf);
        vm.prank(caller);
        uint256 minted = market.supply(assets, onBehalf);
        State memory b = _state();
        assert(_invariant(b));
        assert(b.supplyAssets == a.supplyAssets + assets && b.cash == a.cash + assets);
        assert(b.supplyShares == a.supplyShares + minted);
        assert(market.supplyShares(onBehalf) == sharesBefore + minted);
        assert(b.badDebt == a.badDebt && b.borrowAssets == a.borrowAssets && b.borrowShares == a.borrowShares);
        assert(b.collateralHeld == a.collateralHeld);
    }

    function check_withdraw(address caller, uint256 assets, uint256 shares, address receiver) public {
        State memory a = _start();
        _noTimePassed();
        vm.assume(receiver != address(market));
        uint256 sharesBefore = market.supplyShares(caller);
        vm.prank(caller);
        (uint256 paid, uint256 burned) = market.withdraw(assets, shares, receiver);
        State memory b = _state();
        assert(_invariant(b));
        assert(b.supplyAssets == a.supplyAssets - paid && b.cash == a.cash - paid);
        assert(b.supplyShares == a.supplyShares - burned);
        assert(market.supplyShares(caller) == sharesBefore - burned);
        assert(b.badDebt == a.badDebt && b.borrowAssets == a.borrowAssets && b.borrowShares == a.borrowShares);
        assert(b.collateralHeld == a.collateralHeld);
    }

    function check_supplyCollateral(address caller, uint256 assets, address onBehalf) public {
        State memory a = _start();
        vm.assume(caller != address(market));
        uint256 posted = market.collateral(onBehalf);
        vm.prank(caller);
        market.supplyCollateral(assets, onBehalf);
        State memory b = _state();
        assert(_invariant(b));
        assert(b.collateralHeld == a.collateralHeld + assets && market.collateral(onBehalf) == posted + assets);
        assert(b.cash == a.cash && b.supplyAssets == a.supplyAssets && b.supplyShares == a.supplyShares);
        assert(b.badDebt == a.badDebt && b.borrowAssets == a.borrowAssets && b.borrowShares == a.borrowShares);
    }

    function check_withdrawCollateral(address caller, uint256 assets, address receiver) public {
        State memory a = _start();
        _noTimePassed();
        vm.assume(receiver != address(market));
        uint256 posted = market.collateral(caller);
        vm.prank(caller);
        market.withdrawCollateral(assets, receiver);
        State memory b = _state();
        assert(_invariant(b));
        assert(b.collateralHeld == a.collateralHeld - assets && market.collateral(caller) == posted - assets);
        assert(b.cash == a.cash && b.supplyAssets == a.supplyAssets && b.supplyShares == a.supplyShares);
        assert(b.badDebt == a.badDebt && b.borrowAssets == a.borrowAssets && b.borrowShares == a.borrowShares);
    }

    function check_borrow(address caller, uint256 assets, address receiver) public {
        State memory a = _start();
        _noTimePassed();
        vm.assume(receiver != address(market));
        uint256 sharesBefore = market.borrowShares(caller);
        vm.prank(caller);
        uint256 added = market.borrow(assets, receiver);
        State memory b = _state();
        assert(_invariant(b));
        assert(b.borrowAssets == a.borrowAssets + assets && b.cash == a.cash - assets);
        assert(b.borrowShares == a.borrowShares + added);
        assert(market.borrowShares(caller) == sharesBefore + added);
        assert(b.badDebt == a.badDebt && b.supplyAssets == a.supplyAssets && b.supplyShares == a.supplyShares);
        assert(b.collateralHeld == a.collateralHeld);
    }

    function check_repayByAssets(address caller, uint256 assets, address onBehalf) public {
        (State memory a, State memory b, uint256 paid) = _repay(caller, assets, 0, onBehalf);
        a;
        paid;
        assert(_invariant(b));
    }

    /// @dev The invariant after a repayment by shares follows from the exact post-state proved
    ///      here and `check_lemma_repaymentKeepsTheInvariant`: the solver does not finish the
    ///      two in one query.
    function check_repayByShares(address caller, uint256 shares, address onBehalf) public {
        _repay(caller, 0, shares, onBehalf);
    }

    function _repay(address caller, uint256 assets, uint256 shares, address onBehalf)
        internal
        returns (State memory a, State memory b, uint256 paid)
    {
        a = _start();
        _noTimePassed();
        vm.assume(caller != address(market));
        uint256 sharesBefore = market.borrowShares(onBehalf);
        uint256 burned;
        vm.prank(caller);
        (paid, burned) = market.repay(assets, shares, onBehalf);
        b = _state();
        // Debt falls by what was paid, or to zero when the last shares round above it.
        assert(b.borrowAssets == _floorSub(a.borrowAssets, paid));
        assert(b.cash == a.cash + paid);
        assert(b.borrowShares == a.borrowShares - burned);
        assert(market.borrowShares(onBehalf) == sharesBefore - burned);
        assert(b.badDebt == a.badDebt && b.supplyAssets == a.supplyAssets && b.supplyShares == a.supplyShares);
        assert(b.collateralHeld == a.collateralHeld);
    }

    /// @dev Pure arithmetic: a state reached by the post-state equations of `repay` and
    ///      `liquidate` satisfies the invariant. `writtenOff` is zero for a repayment.
    function check_lemma_repaymentKeepsTheInvariant(State memory a, uint256 paid, uint256 writtenOff) public pure {
        vm.assume(a.cash < type(uint128).max && a.borrowAssets < type(uint128).max && paid < type(uint128).max);
        vm.assume(_invariant(a));
        uint256 debtLeft = _floorSub(a.borrowAssets, paid);
        vm.assume(writtenOff <= debtLeft);
        State memory b = a;
        b.cash = a.cash + paid;
        b.borrowAssets = debtLeft - writtenOff;
        b.supplyAssets = a.supplyAssets - writtenOff;
        assert(_invariant(b));
    }

    function _floorSub(uint256 x, uint256 y) internal pure returns (uint256) {
        return x > y ? x - y : 0;
    }

    // ---------------------------------------------------------------- liquidation
    // Halmos does not finish `liquidate` on the real build: up to eleven `mulDiv` calls, each
    // with its own branches. These are proved on the proofs-only build, where `mulDiv` is a
    // free function. Each states one post-state equation; none depends on what `mulDiv`
    // returns, only on how the contract books the result.

    struct Liquidation {
        State a;
        State b;
        uint256 seized;
        uint256 repaid;
        uint256 sharesBefore;
        uint256 sharesAfter;
        uint256 posted;
        uint256 left;
    }

    function _liquidate(address caller, address borrower, uint256 repaidShares)
        internal
        returns (Liquidation memory l)
    {
        l.a = _start();
        _noTimePassed();
        vm.assume(caller != address(market));
        l.sharesBefore = market.borrowShares(borrower);
        l.posted = market.collateral(borrower);
        vm.prank(caller);
        (l.seized, l.repaid) = market.liquidate(borrower, repaidShares);
        l.b = _state();
        l.sharesAfter = market.borrowShares(borrower);
        l.left = market.collateral(borrower);
    }

    function summary_liquidate_cashRisesByTheRepayment(address caller, address borrower, uint256 shares) public {
        Liquidation memory l = _liquidate(caller, borrower, shares);
        assert(l.b.cash == l.a.cash + l.repaid);
    }

    /// @dev Bad debt is explicit: suppliers lose exactly what `totalBadDebt` gains.
    function summary_liquidate_suppliersLoseExactlyTheBadDebt(address caller, address borrower, uint256 shares) public {
        Liquidation memory l = _liquidate(caller, borrower, shares);
        assert(l.b.badDebt >= l.a.badDebt);
        assert(l.a.supplyAssets - l.b.supplyAssets == l.b.badDebt - l.a.badDebt);
        assert(l.b.supplyShares == l.a.supplyShares);
    }

    function summary_liquidate_debtFallsByRepaymentAndBadDebt(address caller, address borrower, uint256 shares) public {
        Liquidation memory l = _liquidate(caller, borrower, shares);
        assert(l.b.borrowAssets + (l.b.badDebt - l.a.badDebt) == _floorSub(l.a.borrowAssets, l.repaid));
    }

    /// @dev A write-off happens only when the position has no collateral left, and clears it.
    function summary_liquidate_badDebtOnlyWhenCollateralIsGone(address caller, address borrower, uint256 shares)
        public
    {
        Liquidation memory l = _liquidate(caller, borrower, shares);
        if (l.b.badDebt > l.a.badDebt) assert(l.left == 0 && l.sharesAfter == 0);
        if (l.left == 0) assert(l.sharesAfter == 0);
    }

    function summary_liquidate_sharesAndCollateralAreBooked(address caller, address borrower, uint256 shares) public {
        Liquidation memory l = _liquidate(caller, borrower, shares);
        assert(l.a.borrowShares - l.b.borrowShares == l.sharesBefore - l.sharesAfter);
        assert(l.b.collateralHeld == l.a.collateralHeld - l.seized && l.left == l.posted - l.seized);
    }

    function summary_liquidate_keepsTheInvariant(address caller, address borrower, uint256 shares) public {
        Liquidation memory l = _liquidate(caller, borrower, shares);
        assert(_invariant(l.b));
    }

    function check_accrueInterest() public {
        State memory a = _start();
        market.accrueInterest();
        State memory b = _state();
        assert(_invariant(b));
        // Interest is added to debt and to supply alike; no share and no token moves.
        assert(b.borrowAssets >= a.borrowAssets);
        assert(b.borrowAssets - a.borrowAssets == b.supplyAssets - a.supplyAssets);
        assert(b.cash == a.cash && b.badDebt == a.badDebt && b.collateralHeld == a.collateralHeld);
        assert(b.supplyShares == a.supplyShares && b.borrowShares == a.borrowShares);
        assert(market.lastAccrual() == block.timestamp);
    }

    // ------------------------------------------- no instantly liquidatable position
    // Not proved. On the real build, comparing two `mulDiv` results does not finish. On the
    // proofs-only build they are false: they need `mulDiv` to give the same answer twice
    // and to grow with its arguments, which a free function does not.

    function open_borrowLeavesThePositionHealthy(address caller, uint256 assets, address receiver) public {
        _start();
        _noTimePassed();
        vm.assume(receiver != address(market));
        vm.prank(caller);
        market.borrow(assets, receiver);
        assert(market.isHealthy(caller));
    }

    function open_withdrawCollateralLeavesThePositionHealthy(address caller, uint256 assets, address receiver) public {
        _start();
        _noTimePassed();
        vm.assume(receiver != address(market));
        vm.prank(caller);
        market.withdrawCollateral(assets, receiver);
        assert(market.isHealthy(caller));
    }

    function open_aHealthyPositionCannotBeLiquidated(address caller, address borrower, uint256 repaidShares) public {
        _start();
        _noTimePassed();
        vm.assume(market.isHealthy(borrower));
        vm.prank(caller);
        try market.liquidate(borrower, repaidShares) {
            assert(false);
        } catch {}
    }
}

/// @title LendingMarketSpecWitness
/// @notice Runs each proved property once on a concrete market, under `forge test`.
/// @dev A proof from "any state that satisfies the invariant" would hold trivially if no such
///      state let the call succeed. Each witness is one state and one call that do. The
///      mutation run also uses them where Halmos proves a property but times out searching
///      for the counterexample of its mutant (scripts/proofs/run.py).
contract LendingMarketSpecWitness is LendingMarketSpec {
    address internal constant ALICE = address(0xA11CE);
    address internal constant BOB = address(0xB0B);

    function setUp() public override {
        super.setUp();
        oracle.set(2_000e6 * 1e36 / 1e18); // 1 collateral (18 decimals) = 2,000 loan (6 decimals)
        rateModel.set(uint256(0.05e18) / 365 days);
        loan.mint(ALICE, 10_000e6);
        coll.mint(BOB, 10e18);
        vm.prank(ALICE);
        market.supply(1_000e6, ALICE);
        vm.prank(BOB);
        market.supplyCollateral(1e18, BOB);
        vm.prank(BOB);
        market.borrow(500e6, BOB);
    }

    function _anyState() internal override {}

    function test_witness_supply() public {
        check_supply(ALICE, 100e6, ALICE);
    }

    function test_witness_withdraw() public {
        check_withdraw(ALICE, 100e6, 0, ALICE);
    }

    function test_witness_supplyCollateral() public {
        check_supplyCollateral(BOB, 1e18, BOB);
    }

    function test_witness_withdrawCollateral() public {
        check_withdrawCollateral(BOB, 0.1e18, BOB);
    }

    function test_witness_borrow() public {
        check_borrow(BOB, 100e6, BOB);
    }

    function test_witness_repayByAssets() public {
        check_repayByAssets(BOB, 100e6, BOB);
    }

    function test_witness_repayByShares() public {
        check_repayByShares(BOB, market.borrowShares(BOB) / 2, BOB);
    }

    /// @dev The price falls from 2,000 to 550: BOB's debt of 500 is past 86% of his collateral.
    ///      A third of the debt is repaid and collateral is left, so nothing is written off.
    function _priceFalls() internal {
        oracle.set(550e6 * 1e36 / 1e18);
        loan.mint(ALICE, 1_000e6);
    }

    function test_witness_liquidate_cashRisesByTheRepayment() public {
        _priceFalls();
        summary_liquidate_cashRisesByTheRepayment(ALICE, BOB, market.borrowShares(BOB) / 3);
    }

    function test_witness_liquidate_debtFallsByRepaymentAndBadDebt() public {
        _priceFalls();
        summary_liquidate_debtFallsByRepaymentAndBadDebt(ALICE, BOB, market.borrowShares(BOB) / 3);
    }

    function test_witness_liquidate_sharesAndCollateralAreBooked() public {
        _priceFalls();
        summary_liquidate_sharesAndCollateralAreBooked(ALICE, BOB, market.borrowShares(BOB) / 3);
    }

    /// @dev The price falls to a tenth: the collateral cannot cover the debt, the liquidator
    ///      takes all of it and the rest of the debt is written off.
    function _priceCollapses() internal {
        oracle.set(200e6 * 1e36 / 1e18);
        loan.mint(ALICE, 1_000e6);
    }

    function test_witness_liquidate_suppliersLoseExactlyTheBadDebt() public {
        _priceCollapses();
        uint256 before = market.totalBadDebt();
        summary_liquidate_suppliersLoseExactlyTheBadDebt(ALICE, BOB, market.borrowShares(BOB));
        assert(market.totalBadDebt() > before);
    }

    function test_witness_liquidate_badDebtOnlyWhenCollateralIsGone() public {
        _priceCollapses();
        summary_liquidate_badDebtOnlyWhenCollateralIsGone(ALICE, BOB, market.borrowShares(BOB));
        assert(market.collateral(BOB) == 0 && market.borrowShares(BOB) == 0);
    }

    function test_witness_liquidate_keepsTheInvariant() public {
        _priceCollapses();
        summary_liquidate_keepsTheInvariant(ALICE, BOB, market.borrowShares(BOB));
    }

    function test_witness_accrueInterest() public {
        vm.warp(block.timestamp + 30 days);
        uint256 debt = market.totalBorrowAssets();
        check_accrueInterest();
        assert(market.totalBorrowAssets() > debt);
    }
}
