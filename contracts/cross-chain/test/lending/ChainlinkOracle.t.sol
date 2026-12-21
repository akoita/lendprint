// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {AggregatorV3Interface} from "cross-chain/interfaces/AggregatorV3Interface.sol";
import {ChainlinkOracle} from "cross-chain/lending/oracles/ChainlinkOracle.sol";
import {ExchangeRateOracle} from "cross-chain/lending/oracles/ExchangeRateOracle.sol";
import {
    StalePrice,
    InvalidPrice,
    IncompleteRound,
    PriceOutOfBounds,
    SequencerDown,
    SequencerGracePeriod,
    InvalidExchangeRate,
    InvalidOracleConfig
} from "cross-chain/lending/oracles/IOracle.sol";
import {TestAggregator, TestRateSource} from "./OracleTestDoubles.sol";

/// @notice Unit tests for the lending oracle adapters.
/// Market under test: WETH (18 decimals) collateral, USDC (6 decimals) loan, 8-decimal USD feeds.
contract ChainlinkOracleTest is Test {
    uint256 internal constant HEARTBEAT = 1 hours;
    uint256 internal constant MAX_AGE = HEARTBEAT + 10 minutes;
    uint256 internal constant GRACE = 1 hours;

    TestAggregator internal ethUsd;
    TestAggregator internal usdcUsd;
    TestAggregator internal sequencerFeed;
    ChainlinkOracle internal oracle;

    function setUp() public {
        vm.warp(1_700_000_000);
        ethUsd = new TestAggregator(8, 2_000e8);
        usdcUsd = new TestAggregator(8, 1e8);
        sequencerFeed = new TestAggregator(0, 0);
        sequencerFeed.set(0, block.timestamp - 1 days); // up for a day
        oracle = new ChainlinkOracle(_config(ethUsd, 18));
    }

    function _config(AggregatorV3Interface collateralFeed, uint8 collateralDecimals)
        internal
        view
        returns (ChainlinkOracle.Config memory)
    {
        return ChainlinkOracle.Config({
            collateral: ChainlinkOracle.FeedConfig(collateralFeed, MAX_AGE, 100e8, 100_000e8),
            loan: ChainlinkOracle.FeedConfig(usdcUsd, 1 days + 1 hours, 0.9e8, 1.1e8),
            sequencer: sequencerFeed,
            sequencerGracePeriod: GRACE,
            collateralTokenDecimals: collateralDecimals,
            loanTokenDecimals: 6
        });
    }

    // ---------------------------------------------------------------- price maths

    function test_PriceIsLoanUnitsPerCollateralUnitScaled1e36() public view {
        // 1 WETH (1e18 units) = 2,000 USDC (2,000e6 units) => price = 2,000e6 * 1e36 / 1e18.
        assertEq(oracle.price(), 2_000e24);
        assertEq(1e18 * oracle.price() / 1e36, 2_000e6, "1 WETH is worth 2,000 USDC");
    }

    function test_LoanTokenOffPegMovesThePrice() public {
        usdcUsd.set(0.95e8, block.timestamp);
        // 2,000 / 0.95 = 2,105.263157... USDC per WETH, rounded down.
        assertEq(1e18 * oracle.price() / 1e36, 2_105_263_157);
    }

    function testFuzz_PriceMatchesFeedRatio(uint256 ethAnswer, uint256 usdcAnswer) public {
        ethAnswer = bound(ethAnswer, 100e8, 100_000e8);
        usdcAnswer = bound(usdcAnswer, 0.9e8, 1.1e8);
        ethUsd.set(int256(ethAnswer), block.timestamp);
        usdcUsd.set(int256(usdcAnswer), block.timestamp);
        assertEq(oracle.price(), Math.mulDiv(1e24, ethAnswer, usdcAnswer));
    }

    function test_NoLoanFeedMeansOneUsd() public {
        ChainlinkOracle.Config memory config = _config(ethUsd, 18);
        config.loan = ChainlinkOracle.FeedConfig(AggregatorV3Interface(address(0)), 0, 0, 0);
        ChainlinkOracle usdPegged = new ChainlinkOracle(config);
        assertEq(usdPegged.price(), 2_000e24);
    }

    // ---------------------------------------------------------------- untrusted answers

    function test_RevertWhen_StaleRound() public {
        vm.warp(block.timestamp + MAX_AGE + 1);
        sequencerFeed.set(0, block.timestamp - 1 days);
        vm.expectRevert(
            abi.encodeWithSelector(StalePrice.selector, address(ethUsd), block.timestamp - MAX_AGE - 1, MAX_AGE)
        );
        oracle.price();
    }

    function test_AcceptsRoundExactlyAtMaxAge() public {
        uint256 updated = block.timestamp;
        vm.warp(updated + MAX_AGE);
        usdcUsd.set(1e8, block.timestamp);
        assertEq(oracle.price(), 2_000e24);
    }

    function test_RevertWhen_TimestampInTheFuture() public {
        ethUsd.set(2_000e8, block.timestamp + 1);
        vm.expectRevert(abi.encodeWithSelector(StalePrice.selector, address(ethUsd), block.timestamp + 1, MAX_AGE));
        oracle.price();
    }

    function test_RevertWhen_ZeroPrice() public {
        ethUsd.set(0, block.timestamp);
        vm.expectRevert(abi.encodeWithSelector(InvalidPrice.selector, address(ethUsd), int256(0)));
        oracle.price();
    }

    function test_RevertWhen_NegativePrice() public {
        ethUsd.set(-1, block.timestamp);
        vm.expectRevert(abi.encodeWithSelector(InvalidPrice.selector, address(ethUsd), int256(-1)));
        oracle.price();
    }

    function test_RevertWhen_IncompleteRound() public {
        ethUsd.setIncomplete();
        vm.expectRevert(
            abi.encodeWithSelector(
                IncompleteRound.selector, address(ethUsd), ethUsd.roundId(), ethUsd.answeredInRound()
            )
        );
        oracle.price();
    }

    function test_RevertWhen_BelowMinimum() public {
        ethUsd.set(99e8, block.timestamp);
        vm.expectRevert(abi.encodeWithSelector(PriceOutOfBounds.selector, address(ethUsd), 99e8, 100e8, 100_000e8));
        oracle.price();
    }

    function test_RevertWhen_AboveMaximum() public {
        ethUsd.set(100_001e8, block.timestamp);
        vm.expectRevert(abi.encodeWithSelector(PriceOutOfBounds.selector, address(ethUsd), 100_001e8, 100e8, 100_000e8));
        oracle.price();
    }

    function test_RevertWhen_LoanFeedDepegsBeyondBounds() public {
        usdcUsd.set(0.85e8, block.timestamp);
        vm.expectRevert(abi.encodeWithSelector(PriceOutOfBounds.selector, address(usdcUsd), 0.85e8, 0.9e8, 1.1e8));
        oracle.price();
    }

    // ---------------------------------------------------------------- L2 sequencer

    function test_RevertWhen_SequencerDown() public {
        sequencerFeed.set(1, block.timestamp - 10 minutes);
        vm.expectRevert(SequencerDown.selector);
        oracle.price();
    }

    function test_RevertWhen_SequencerJustRestarted() public {
        uint256 restartedAt = block.timestamp - 30 minutes;
        sequencerFeed.set(0, restartedAt);
        vm.expectRevert(abi.encodeWithSelector(SequencerGracePeriod.selector, restartedAt, GRACE));
        oracle.price();
    }

    function test_PriceResumesAfterGracePeriod() public {
        sequencerFeed.set(0, block.timestamp - GRACE - 1);
        assertEq(oracle.price(), 2_000e24);
    }

    function test_RevertWhen_SequencerRoundUninitialised() public {
        sequencerFeed.set(0, 0);
        vm.expectRevert(SequencerDown.selector);
        oracle.price();
    }

    function test_NoSequencerOnL1() public {
        ChainlinkOracle.Config memory config = _config(ethUsd, 18);
        config.sequencer = AggregatorV3Interface(address(0));
        ChainlinkOracle l1 = new ChainlinkOracle(config);
        sequencerFeed.set(1, block.timestamp); // irrelevant on L1
        assertEq(l1.price(), 2_000e24);
    }

    // ---------------------------------------------------------------- market hours

    /// A tokenized-equity feed stops updating while its market is closed. After 48 hours with
    /// no update the price is untrusted, so every price-dependent action stops (see the
    /// "Oracle failure behaviour" table in LENDING_CORE.md); it resumes with the next round.
    function test_FeedFrozenFor48HoursRevertsThenResumes() public {
        TestAggregator equityUsd = new TestAggregator(8, 450e8);
        ChainlinkOracle.Config memory config = _config(equityUsd, 18);
        config.collateral.maxAge = 26 hours; // daily heartbeat + 2 hours margin
        ChainlinkOracle equityOracle = new ChainlinkOracle(config);
        uint256 frozenAt = 1_700_000_000; // literal: via_ir may reuse a cached block.timestamp across vm.warp

        vm.warp(frozenAt + 48 hours);
        sequencerFeed.set(0, block.timestamp - 1 days);
        usdcUsd.set(1e8, block.timestamp);
        vm.expectRevert(abi.encodeWithSelector(StalePrice.selector, address(equityUsd), frozenAt, 26 hours));
        equityOracle.price();

        equityUsd.set(440e8, block.timestamp); // market reopens
        assertEq(1e18 * equityOracle.price() / 1e36, 440e6);
    }

    // ---------------------------------------------------------------- configuration

    function test_RevertWhen_ConfigInvalid() public {
        ChainlinkOracle.Config memory config = _config(ethUsd, 18);
        config.collateral.maxAge = 0;
        vm.expectRevert(InvalidOracleConfig.selector);
        new ChainlinkOracle(config);

        config = _config(ethUsd, 18);
        config.collateral.minAnswer = 0;
        vm.expectRevert(InvalidOracleConfig.selector);
        new ChainlinkOracle(config);

        config = _config(ethUsd, 18);
        config.collateral.maxAnswer = 1;
        vm.expectRevert(InvalidOracleConfig.selector);
        new ChainlinkOracle(config);

        config = _config(AggregatorV3Interface(address(0)), 18);
        vm.expectRevert(InvalidOracleConfig.selector);
        new ChainlinkOracle(config);
    }

    function test_HandlesTokenDecimalsAboveLoanDecimals() public {
        TestAggregator wbtcUsd = new TestAggregator(8, 60_000e8);
        ChainlinkOracle.Config memory config = _config(wbtcUsd, 8);
        config.collateral.maxAnswer = 0;
        ChainlinkOracle btcOracle = new ChainlinkOracle(config);
        // 1 WBTC (1e8 units) = 60,000 USDC (60,000e6 units).
        assertEq(1e8 * btcOracle.price() / 1e36, 60_000e6);
    }
}

/// @notice Unit tests for the exchange-rate composite.
contract ExchangeRateOracleTest is Test {
    TestAggregator internal ethUsd;
    TestAggregator internal usdcUsd;
    TestRateSource internal wsteth;
    ExchangeRateOracle internal oracle;

    function setUp() public {
        vm.warp(1_700_000_000);
        ethUsd = new TestAggregator(8, 2_000e8);
        usdcUsd = new TestAggregator(8, 1e8);
        wsteth = new TestRateSource(1.2e18); // 1 wstETH = 1.2 stETH
        ChainlinkOracle.Config memory config = ChainlinkOracle.Config({
            collateral: ChainlinkOracle.FeedConfig(ethUsd, 1 hours, 1, 0),
            loan: ChainlinkOracle.FeedConfig(usdcUsd, 1 days, 1, 0),
            sequencer: AggregatorV3Interface(address(0)),
            sequencerGracePeriod: 0,
            collateralTokenDecimals: 18,
            loanTokenDecimals: 6
        });
        oracle = new ExchangeRateOracle(config, wsteth, 1_000); // at most +10% a year
    }

    function test_PricesThroughUnderlyingAndRate() public view {
        // 2,000 USD * 1.2 = 2,400 USDC per wstETH.
        assertEq(1e18 * oracle.price() / 1e36, 2_400e6);
    }

    function test_ExchangeRateJumpIsCapped() public {
        // An attacker donates and the reported rate jumps 50% in one block.
        wsteth.setRate(1.8e18);
        assertEq(oracle.exchangeRate(), 1.2e18, "no growth allowed after 0 seconds");
        assertEq(1e18 * oracle.price() / 1e36, 2_400e6, "price ignores the jump");

        // Half a year later the cap is 1.2 * (1 + 10% * 0.5) = 1.26.
        vm.warp(block.timestamp + 365 days / 2);
        ethUsd.set(2_000e8, block.timestamp);
        usdcUsd.set(1e8, block.timestamp);
        assertEq(oracle.exchangeRate(), 1.26e18);
        assertEq(1e18 * oracle.price() / 1e36, 2_520e6);
    }

    function test_NormalGrowthPassesThrough() public {
        vm.warp(block.timestamp + 365 days);
        ethUsd.set(2_000e8, block.timestamp);
        usdcUsd.set(1e8, block.timestamp);
        wsteth.setRate(1.236e18); // +3% a year, under the cap
        assertEq(oracle.exchangeRate(), 1.236e18);
    }

    function test_RateDecreasePassesThroughAtOnce() public {
        wsteth.setRate(1.1e18); // slashing
        assertEq(1e18 * oracle.price() / 1e36, 2_200e6);
    }

    function test_RevertWhen_RateIsZero() public {
        wsteth.setRate(0);
        vm.expectRevert(InvalidExchangeRate.selector);
        oracle.price();
    }

    function test_UnderlyingFeedChecksStillApply() public {
        vm.warp(block.timestamp + 1 hours + 1);
        usdcUsd.set(1e8, block.timestamp);
        vm.expectRevert(
            abi.encodeWithSelector(StalePrice.selector, address(ethUsd), block.timestamp - 1 hours - 1, 1 hours)
        );
        oracle.price();
    }
}
