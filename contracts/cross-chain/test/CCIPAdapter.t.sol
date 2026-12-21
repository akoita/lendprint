// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {CCIPAdapter} from "../src/adapters/CCIPAdapter.sol";
import {BridgeManaged} from "../src/base/BridgeManaged.sol";
import {CCIPChainSelectors} from "../src/adapters/CCIPChainSelectors.sol";
import {MockCCIPRouter} from "./mocks/MockCCIPRouter.sol";
import {MockLINK} from "./mocks/MockLINK.sol";

/// @notice Helper that cannot receive ETH — used to prove the refund-failure path.
contract NoReceiveCaller {
    function send(CCIPAdapter adapter, string memory chain, string memory dest, bytes memory payload)
        external
        payable
        returns (bytes32)
    {
        return adapter.sendMessage{value: msg.value}(chain, dest, payload, address(0));
    }
}

contract CCIPAdapterTest is Test {
    CCIPAdapter public adapter;
    MockCCIPRouter public mockRouter;
    MockLINK public link;

    string internal constant DEST = "0x1234567890123456789012345678901234567890";
    bytes internal payload;

    // Adapter must use CCIP EVMExtraArgsV2 (v1.5+ lanes require the
    // out-of-order-execution flag): tag 0x181dcf10 ++ abi.encode(gasLimit, allowOOO)
    bytes4 internal constant EVM_EXTRA_ARGS_V2_TAG = 0x181dcf10;

    function setUp() public {
        mockRouter = new MockCCIPRouter();
        link = new MockLINK();

        (uint64[] memory selectors, string[] memory names) = CCIPChainSelectors.testnetConfig();
        // This test contract acts as the BridgeManager so its direct sendMessage calls pass the gate.
        adapter = new CCIPAdapter(address(this), address(mockRouter), address(link), selectors, names);
    }

    receive() external payable {} // accept fee refunds

    function _freshPayload(string memory tag) internal pure returns (bytes memory) {
        return abi.encode("test", tag);
    }

    // ---------------------------------------------------------------- selectors

    /// The Nov-2025 outage was a selector mismatch (BRIDGE_STATUS.md). The canonical
    /// values from the CCIP directory must resolve for all sprint chains.
    function testCanonicalSelectorResolution() public view {
        assertEq(adapter.chainNameToSelector("ethereum"), 16015286601757825753, "Sepolia selector");
        assertEq(adapter.chainNameToSelector("polygon"), 16281711391670634445, "Amoy selector");
        assertEq(adapter.chainNameToSelector("base"), 10344971235874465080, "Base Sepolia selector");
    }

    function testBaseSepoliaIsSupported() public view {
        assertTrue(adapter.isChainSupported("base"), "Base Sepolia must be a supported destination");
    }

    function testGetProtocolName() public view {
        assertEq(adapter.getProtocolName(), "ccip");
    }

    function testGetSupportedChains() public view {
        string[] memory chains = adapter.getSupportedChains();
        assertEq(chains.length, 4);
        assertEq(chains[2], "base");
    }

    // ---------------------------------------------------------------- fees

    function testGetFeeReturnsNonZero() public view {
        uint256 feeNative = adapter.getFee("base", abi.encode("test", "fee"), address(0));
        uint256 feeLink = adapter.getFee("base", abi.encode("test", "fee"), address(link));
        assertGt(feeNative, 0, "native fee");
        assertGt(feeLink, 0, "LINK fee");
    }

    function testGetFeeRevertsOnUnsupportedFeeToken() public {
        vm.expectRevert(bytes("Unsupported fee token"));
        adapter.getFee("base", abi.encode("x"), address(0xdead));
    }

    function testGetFeeRevertsOnUnsupportedChain() public {
        vm.expectRevert(bytes("Unsupported destination chain"));
        adapter.getFee("unsupported", abi.encode("x"), address(0));
    }

    /// estimateGas (IBridgeAdapter) must quote the SAME message shape sendMessage
    /// sends — the old adapter quoted empty extraArgs but sent V1 args, so quotes
    /// never matched reality.
    function testEstimateMatchesActualSend() public {
        payload = _freshPayload("match");
        uint256 quoted = adapter.estimateGas("base", payload);
        assertEq(quoted, adapter.getFee("base", payload, address(0)), "estimateGas == getFee(native)");

        adapter.sendMessage{value: quoted}("base", DEST, payload, address(0));
        assertEq(mockRouter.lastValue(), quoted, "quoted fee must equal the value actually sent to the router");
    }

    // ---------------------------------------------------------------- native payment

    function testSendNativeForwardsExactFee() public {
        payload = _freshPayload("native");
        uint256 fee = adapter.getFee("base", payload, address(0));

        bytes32 messageId = adapter.sendMessage{value: fee}("base", DEST, payload, address(0));

        assertTrue(messageId != bytes32(0));
        assertEq(mockRouter.lastValue(), fee, "router must receive exactly the fee");
        assertEq(mockRouter.lastFeeToken(), address(0), "native fee token");
        assertEq(address(adapter).balance, 0, "no ETH may strand in the adapter");
    }

    function testSendNativeRefundsExcess() public {
        payload = _freshPayload("refund");
        uint256 fee = adapter.getFee("base", payload, address(0));
        uint256 balanceBefore = address(this).balance;

        adapter.sendMessage{value: fee + 0.5 ether}("base", DEST, payload, address(0));

        assertEq(balanceBefore - address(this).balance, fee, "only the fee may be spent; excess refunded");
        assertEq(mockRouter.lastValue(), fee, "router receives exactly the fee");
        assertEq(address(adapter).balance, 0, "no ETH may strand in the adapter");
    }

    function testSendNativeRevertsWhenRefundFails() public {
        payload = _freshPayload("norefund");
        NoReceiveCaller caller = new NoReceiveCaller();

        // The refund is sent to msg.sender (the BridgeManager). Deploy a dedicated
        // adapter managed by the non-receiving caller so the refund itself fails —
        // and so the caller passes the onlyBridgeManager gate.
        (uint64[] memory selectors, string[] memory names) = CCIPChainSelectors.testnetConfig();
        CCIPAdapter guarded = new CCIPAdapter(address(caller), address(mockRouter), address(link), selectors, names);
        uint256 fee = guarded.getFee("base", payload, address(0));

        vm.expectRevert(bytes("Refund failed"));
        caller.send{value: fee + 1 ether}(guarded, "base", DEST, payload);
    }

    function testSendNativeRevertsOnInsufficientFee() public {
        payload = _freshPayload("short");
        uint256 fee = adapter.getFee("base", payload, address(0));

        vm.expectRevert(bytes("Insufficient native fee"));
        adapter.sendMessage{value: fee - 1}("base", DEST, payload, address(0));
    }

    // ---------------------------------------------------------------- LINK payment

    function testSendWithLinkPaysFeeInLink() public {
        payload = _freshPayload("link");
        uint256 fee = adapter.getFee("base", payload, address(link));
        link.mint(address(adapter), 10 ether);

        bytes32 messageId = adapter.sendMessage("base", DEST, payload, address(link));

        assertTrue(messageId != bytes32(0));
        assertEq(mockRouter.lastFeeToken(), address(link), "fee paid in LINK");
        assertEq(link.balanceOf(address(mockRouter)), fee, "router pulled exactly the LINK fee");
        assertEq(mockRouter.lastValue(), 0, "no native value on the LINK path");
    }

    /// Issue #46 acceptance: fallback to native when LINK cannot cover the fee.
    function testSendWithLinkFallsBackToNative() public {
        payload = _freshPayload("fallback");
        uint256 nativeFee = adapter.getFee("base", payload, address(0));
        // adapter holds no LINK

        bytes32 messageId = adapter.sendMessage{value: nativeFee}("base", DEST, payload, address(link));

        assertTrue(messageId != bytes32(0));
        assertEq(mockRouter.lastFeeToken(), address(0), "fell back to native fee payment");
        assertEq(mockRouter.lastValue(), nativeFee);
    }

    function testSendWithLinkRevertsWhenNoFallbackFunds() public {
        payload = _freshPayload("stuck");
        vm.expectRevert(bytes("Insufficient native fee"));
        adapter.sendMessage("base", DEST, payload, address(link));
    }

    // ---------------------------------------------------------------- message shape

    function testExtraArgsAreEvmV2WithOutOfOrderExecution() public {
        payload = _freshPayload("args");
        uint256 fee = adapter.getFee("polygon", payload, address(0));
        adapter.sendMessage{value: fee}("polygon", DEST, payload, address(0));

        bytes memory args = mockRouter.lastExtraArgs();
        assertEq(bytes4(args), EVM_EXTRA_ARGS_V2_TAG, "must use EVMExtraArgsV2 (CCIP v1.5+)");

        // strip the 4-byte tag, decode (gasLimit, allowOutOfOrderExecution)
        bytes memory body = new bytes(args.length - 4);
        for (uint256 i = 0; i < body.length; i++) {
            body[i] = args[i + 4];
        }
        (uint256 gasLimit, bool allowOutOfOrder) = abi.decode(body, (uint256, bool));
        assertEq(gasLimit, 200_000, "destination gas limit");
        assertTrue(allowOutOfOrder, "v1.5+ lanes require out-of-order execution enabled");
    }

    function testReceiverIsPacked20Bytes() public {
        payload = _freshPayload("recv");
        uint256 fee = adapter.getFee("base", payload, address(0));
        adapter.sendMessage{value: fee}("base", DEST, payload, address(0));

        // CCIP requires abi.encodePacked(address) — 20 bytes, not 32
        assertEq(mockRouter.lastReceiver().length, 20, "receiver must be packed 20 bytes");
    }

    // ---------------------------------------------------------------- fuzz

    /// For ANY payload, the quoted fee must equal what the router actually
    /// receives — quote/send divergence is the bug class this PR fixes.
    function testFuzz_QuoteAlwaysMatchesSend(bytes memory anyPayload) public {
        vm.assume(anyPayload.length <= 4096);
        uint256 fee = adapter.getFee("base", anyPayload, address(0));
        adapter.sendMessage{value: fee}("base", DEST, anyPayload, address(0));
        assertEq(mockRouter.lastValue(), fee);
        assertEq(address(adapter).balance, 0);
    }

    // ---------------------------------------------------------------- guards

    function test_RevertWhen_UnsupportedChain() public {
        vm.expectRevert(bytes("Unsupported destination chain"));
        adapter.sendMessage{value: 0.01 ether}("unsupported", DEST, abi.encode("x"), address(0));
    }

    // ---------------------------------------------------------------- access control (#291)

    /// The adapter can hold pre-funded LINK, so sendMessage must be gated to the
    /// BridgeManager — otherwise anyone can drain it via junk messages (F4).
    function test_RevertWhen_SendMessageCallerIsNotBridgeManager() public {
        payload = _freshPayload("gate");
        uint256 fee = adapter.getFee("base", payload, address(0));
        address stranger = address(0xBEEF);
        vm.deal(stranger, 1 ether);

        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(BridgeManaged.NotBridgeManager.selector, stranger));
        adapter.sendMessage{value: fee}("base", DEST, payload, address(0));
    }
}
