// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import "forge-std/Test.sol";
import "../src/CrossChainVaultBase.sol";
import "../src/InterestRateModel.sol";
import "../src/interfaces/IMultiTokenPriceOracle.sol";
import {Client as CCIPInbound} from "../src/interfaces/ICCIPReceiver.sol";
import {CCIPReceiver} from "../src/base/CCIPReceiver.sol";
import {MockCCIPRouter} from "./mocks/MockCCIPRouter.sol";
import "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";

// Minimal ERC20 for collateral accounting
contract CCIPMockERC20 is ERC20 {
    constructor() ERC20("Mock", "MOCK") {}

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }
}

// Minimal oracle satisfying IMultiTokenPriceOracle (only used for token support/pricing).
contract CCIPMockOracle is IMultiTokenPriceOracle {
    mapping(address => uint256) public prices;

    constructor() {
        prices[address(0)] = 2000e8;
    }

    function setPrice(address token, uint256 price) external {
        prices[token] = price;
    }

    function getNativePrice() external view override returns (uint256) {
        return prices[address(0)];
    }

    function convertToUSD(uint256 amount) external view override returns (uint256) {
        return (amount * prices[address(0)]) / 1e8;
    }

    function convertFromUSD(uint256 usdValue) external view override returns (uint256) {
        return (usdValue * 1e8) / prices[address(0)];
    }

    function getTokenPrice(address token) external view override returns (uint256) {
        return prices[token];
    }

    function convertTokenToUSD(address token, uint256 amount) external view override returns (uint256) {
        return (amount * prices[token]) / 1e8;
    }

    function convertUSDToToken(address token, uint256 usdValue) external view override returns (uint256) {
        if (prices[token] == 0) return 0;
        return (usdValue * 1e8) / prices[token];
    }

    function isTokenSupported(address token) external view override returns (bool) {
        return prices[token] > 0;
    }

    function getTokenDecimals(address) external pure override returns (uint8) {
        return 18;
    }
}

/// @title CrossChainVaultCCIPInbound
/// @notice Trust-discipline tests for the inbound CCIP path (#290): router gating,
///         CCIP-native trusted-remote allowlist, selector scoping, and messageId replay.
contract CrossChainVaultCCIPInbound is Test {
    CrossChainVaultBase public vault;
    InterestRateModel public rateModel;
    CCIPMockOracle public oracle;
    CCIPMockERC20 public token;
    MockCCIPRouter public router;

    address public owner = address(this);
    address public gateway = address(0x9999);
    address public gasService = address(0x8888);

    // A sibling EVM vault on the source chain, allowlisted below.
    address public siblingVault = address(0x5170B);
    uint64 public constant SELECTOR_A = 16015286601757825753; // e.g. Sepolia
    uint64 public constant SELECTOR_B = 10344971235874465080; // e.g. Base Sepolia

    address public user = address(0xBEEF);
    uint256 public constant AMOUNT = 1_000e18;

    event CrossChainDepositCCIP(
        uint64 sourceChainSelector, address indexed user, address indexed token, uint256 amount
    );

    function setUp() public {
        rateModel = new InterestRateModel();
        oracle = new CCIPMockOracle();
        vault = new CrossChainVaultBase(gateway, gasService, address(oracle), address(rateModel));

        token = new CCIPMockERC20();
        oracle.setPrice(address(token), 1e8);
        vault.addToken(address(token), 9000);

        router = new MockCCIPRouter();

        // Owner wiring (this contract deployed the vault, so it is owner).
        vault.setCCIPRouter(address(router));
        vault.setTrustedRemoteCCIP(SELECTOR_A, siblingVault, true);
    }

    // Helper: build an inbound message.
    function _msg(bytes32 messageId, uint64 selector, address sender, address user_, address token_, uint256 amount)
        internal
        pure
        returns (CCIPInbound.Any2EVMMessage memory)
    {
        return CCIPInbound.Any2EVMMessage({
            messageId: messageId,
            sourceChainSelector: selector,
            sender: abi.encode(sender),
            data: abi.encode(user_, token_, amount),
            destTokenAmounts: new CCIPInbound.EVMTokenAmount[](0)
        });
    }

    function _deposited(address u) internal view returns (uint256 dep) {
        (dep,,,) = vault.getUserTokenCollateral(u, address(token));
    }

    // 1. Untrusted sender -> reverts, zero credit.
    function testUntrustedCCIPSourceReverts() public {
        address attacker = address(0xBAD);
        CCIPInbound.Any2EVMMessage memory m = _msg(keccak256("m1"), SELECTOR_A, attacker, user, address(token), AMOUNT);

        vm.expectRevert("Untrusted CCIP source");
        router.deliver(address(vault), m);

        assertEq(_deposited(user), 0, "no credit on untrusted source");
        assertEq(vault.totalDeposited(address(token)), 0, "totalDeposited unchanged");
    }

    // 2. Trusted sender -> collateral + totalDeposited increase; event emitted.
    function testTrustedCCIPSourceCredits() public {
        CCIPInbound.Any2EVMMessage memory m =
            _msg(keccak256("m2"), SELECTOR_A, siblingVault, user, address(token), AMOUNT);

        vm.expectEmit(true, true, false, true, address(vault));
        emit CrossChainDepositCCIP(SELECTOR_A, user, address(token), AMOUNT);
        router.deliver(address(vault), m);

        assertEq(_deposited(user), AMOUNT, "collateral credited");
        assertEq(vault.totalDeposited(address(token)), AMOUNT, "totalDeposited increased");
        assertTrue(vault.processedCCIPMessages(keccak256("m2")), "messageId marked processed");
    }

    // 3. Replay: same messageId twice -> second reverts, credited once.
    function testCCIPReplayReverts() public {
        CCIPInbound.Any2EVMMessage memory m =
            _msg(keccak256("replay"), SELECTOR_A, siblingVault, user, address(token), AMOUNT);

        router.deliver(address(vault), m);
        assertEq(_deposited(user), AMOUNT, "credited once");

        vm.expectRevert("CCIP message already processed");
        router.deliver(address(vault), m);

        assertEq(_deposited(user), AMOUNT, "still credited exactly once");
        assertEq(vault.totalDeposited(address(token)), AMOUNT, "totalDeposited not double-counted");
    }

    // 4. Distinct messageIds both credit.
    function testDistinctCCIPMessagesBothCredit() public {
        router.deliver(address(vault), _msg(keccak256("a"), SELECTOR_A, siblingVault, user, address(token), AMOUNT));
        router.deliver(address(vault), _msg(keccak256("b"), SELECTOR_A, siblingVault, user, address(token), AMOUNT));

        assertEq(_deposited(user), AMOUNT * 2, "both messages credited");
        assertEq(vault.totalDeposited(address(token)), AMOUNT * 2, "totalDeposited reflects both");
    }

    // 5. onlyRouter: direct call from a non-router reverts; and reverts when router unset.
    function testCcipReceiveOnlyRouter() public {
        CCIPInbound.Any2EVMMessage memory m =
            _msg(keccak256("direct"), SELECTOR_A, siblingVault, user, address(token), AMOUNT);

        // Direct call from a non-router address (this test contract) reverts.
        vm.expectRevert(abi.encodeWithSelector(CCIPReceiver.UnauthorizedRouter.selector, address(this)));
        vault.ccipReceive(m);

        // Fresh vault with NO router set -> any delivery reverts.
        CrossChainVaultBase v2 = new CrossChainVaultBase(gateway, gasService, address(oracle), address(rateModel));
        v2.setTrustedRemoteCCIP(SELECTOR_A, siblingVault, true);
        vm.expectRevert(abi.encodeWithSelector(CCIPReceiver.UnauthorizedRouter.selector, address(router)));
        router.deliver(address(v2), m);

        assertEq(_deposited(user), 0, "no credit through the gate");
    }

    // 6. Both setters are owner-gated.
    function testSetCCIPRouterAndTrustedOnlyOwner() public {
        address stranger = address(0xC0FFEE);

        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        vault.setCCIPRouter(address(router));

        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, stranger));
        vault.setTrustedRemoteCCIP(SELECTOR_A, siblingVault, true);

        // Owner succeeds.
        vault.setCCIPRouter(address(router));
        vault.setTrustedRemoteCCIP(SELECTOR_B, siblingVault, true);
        assertTrue(vault.trustedRemoteCCIP(SELECTOR_B, siblingVault), "owner set succeeded");
    }

    // 7. Selector scoping: allowlisted on SELECTOR_A is rejected when arriving on SELECTOR_B.
    function testSelectorScoping() public {
        // siblingVault is trusted for SELECTOR_A only (setUp). Same sender, different selector.
        CCIPInbound.Any2EVMMessage memory m =
            _msg(keccak256("scoped"), SELECTOR_B, siblingVault, user, address(token), AMOUNT);

        vm.expectRevert("Untrusted CCIP source");
        router.deliver(address(vault), m);

        assertEq(_deposited(user), 0, "cross-selector spoof rejected");

        // After allowlisting SELECTOR_B, the same message credits.
        vault.setTrustedRemoteCCIP(SELECTOR_B, siblingVault, true);
        router.deliver(address(vault), m);
        assertEq(_deposited(user), AMOUNT, "credits once allowlisted for the selector");
    }
}
