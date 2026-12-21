// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test, console2} from "forge-std/Test.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {CrossChainVault} from "../../src/CrossChainVault.sol";
import {InterestRateModel} from "../../src/InterestRateModel.sol";

/// @notice Plain 18-decimal ERC-20 with an open mint, for test setup only.
contract RegressionToken is ERC20 {
    constructor(string memory name, string memory symbol) ERC20(name, symbol) {}

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }
}

/// @notice Test double for the vault's price oracle. Prices are USD with 18 decimals and
///         `address(0)` is native ETH. It has no staleness logic on purpose: these tests
///         isolate the vault's accounting, not oracle failure modes (#332 covers those).
contract RegressionOracle {
    mapping(address => uint256) public prices;

    function setPrice(address token, uint256 price) external {
        prices[token] = price;
    }

    function getTokenPrice(address token) external view returns (uint256) {
        return prices[token];
    }

    function convertTokenToUSD(address token, uint256 amount) external view returns (uint256) {
        return (amount * prices[token]) / 1e18;
    }

    function convertToUSD(uint256 amount) external view returns (uint256) {
        return (amount * prices[address(0)]) / 1e18;
    }

    function convertUSDToToken(address token, uint256 usdAmount) external view returns (uint256) {
        return prices[token] == 0 ? 0 : (usdAmount * 1e18) / prices[token];
    }
}

/// @title RegressionBase
/// @notice Shared setup for the known-flaw regression tests of the original vault (#330).
///
/// Each test builds a concrete scenario, computes whether the CORRECT property holds, and
/// passes it to `_assertKnownFlaw`. On the original vault the property does not hold, so the
/// test passes and logs `KNOWN FLAW reproduced`. If the flaw stops reproducing (someone fixes
/// or changes the old code), the test FAILS, so the status can never drift silently.
///
/// These are expected failures made visible, not hidden: they run in every `forge test`,
/// their names start with `test_KnownFlaw_`, and the log line states the flaw. The new
/// lending contract (#331) reuses each scenario with the property asserted to hold.
abstract contract RegressionBase is Test {
    CrossChainVault internal vault;
    InterestRateModel internal rateModel;
    RegressionOracle internal oracle;
    RegressionToken internal weth;
    RegressionToken internal usdc;

    address internal supplier = makeAddr("supplier");
    address internal borrower = makeAddr("borrower");
    address internal liquidator = makeAddr("liquidator");

    uint256 internal constant WETH_PRICE = 2_000e18;
    uint256 internal constant USDC_PRICE = 1e18;
    /// Collateral factor given to both tokens, in basis points.
    uint256 internal constant COLLATERAL_FACTOR = 8_000;

    function setUp() public virtual {
        oracle = new RegressionOracle();
        rateModel = new InterestRateModel();
        weth = new RegressionToken("Wrapped Ether", "WETH");
        usdc = new RegressionToken("USD Coin", "USDC");

        vault =
            new CrossChainVault(makeAddr("axelarGateway"), makeAddr("gasService"), address(oracle), address(rateModel));
        vault.addToken(address(weth), COLLATERAL_FACTOR);
        vault.addToken(address(usdc), COLLATERAL_FACTOR);

        oracle.setPrice(address(0), WETH_PRICE);
        oracle.setPrice(address(weth), WETH_PRICE);
        oracle.setPrice(address(usdc), USDC_PRICE);
    }

    /// @dev Deposit `amount` of `token` into the vault as `who`.
    function _deposit(address who, RegressionToken token, uint256 amount) internal {
        token.mint(who, amount);
        vm.startPrank(who);
        token.approve(address(vault), amount);
        vault.depositToken(address(token), amount);
        vm.stopPrank();
    }

    /// @dev Pass when the correct property does NOT hold on the original vault; fail when it does.
    function _assertKnownFlaw(string memory flaw, bool correctPropertyHolds) internal pure {
        assertFalse(correctPropertyHolds, string.concat("Flaw no longer reproduces, update #330/#331: ", flaw));
        console2.log("KNOWN FLAW reproduced on the original vault (#330):", flaw);
    }
}
