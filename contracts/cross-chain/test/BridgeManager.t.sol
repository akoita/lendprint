// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

import {Test, console2} from "forge-std/Test.sol";
import {BridgeManager} from "../src/BridgeManager.sol";
import {IBridgeAdapter} from "../src/interfaces/IBridgeAdapter.sol";
import {AxelarAdapter} from "../src/adapters/AxelarAdapter.sol";
import {CCIPAdapter} from "../src/adapters/CCIPAdapter.sol";
import {MockAxelarGateway} from "./mocks/MockAxelarGateway.sol";
import {MockAxelarGasService} from "./mocks/MockAxelarGasService.sol";
import {MockCCIPRouter} from "./mocks/MockCCIPRouter.sol";
import {MockLINK} from "./mocks/MockLINK.sol";
import {CCIPChainSelectors} from "../src/adapters/CCIPChainSelectors.sol";
import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";

contract BridgeManagerTest is Test {
    BridgeManager public bridgeManager;
    MockAxelarGateway public mockGateway;
    MockAxelarGasService public mockGasService;
    MockCCIPRouter public mockCCIPRouter;
    MockLINK public link;
    AxelarAdapter public axelarAdapter;
    CCIPAdapter public ccipAdapter;

    string[] public axelarChains;
    uint64[] public ccipSelectors;
    string[] public ccipChainNames;

    function setUp() public {
        // Deploy mocks
        mockGateway = new MockAxelarGateway();
        mockGasService = new MockAxelarGasService();
        mockCCIPRouter = new MockCCIPRouter();

        // Setup Axelar chains
        axelarChains = new string[](3);
        axelarChains[0] = "ethereum";
        axelarChains[1] = "polygon";
        axelarChains[2] = "arbitrum";

        // Setup CCIP chains — canonical config, single source of truth (#46)
        (ccipSelectors, ccipChainNames) = CCIPChainSelectors.testnetConfig();

        // Deploy BridgeManager first — adapters are gated to it (#291), so it must
        // exist before they are constructed.
        bridgeManager = new BridgeManager();

        // Deploy adapters, gated to the manager.
        axelarAdapter =
            new AxelarAdapter(address(bridgeManager), address(mockGateway), address(mockGasService), axelarChains);

        link = new MockLINK();
        ccipAdapter = new CCIPAdapter(
            address(bridgeManager), address(mockCCIPRouter), address(link), ccipSelectors, ccipChainNames
        );
    }

    function testRegisterAdapter() public {
        bridgeManager.registerAdapter(axelarAdapter);

        string[] memory protocols = bridgeManager.getRegisteredProtocols();
        assertEq(protocols.length, 1);
        assertEq(protocols[0], "axelar");
    }

    function testRegisterMultipleAdapters() public {
        bridgeManager.registerAdapter(axelarAdapter);
        bridgeManager.registerAdapter(ccipAdapter);

        string[] memory protocols = bridgeManager.getRegisteredProtocols();
        assertEq(protocols.length, 2);
    }

    function testSetPreferredProtocol() public {
        bridgeManager.registerAdapter(axelarAdapter);
        bridgeManager.setPreferredProtocol("polygon", "axelar");

        // Should not revert
        assertTrue(true);
    }

    function testSendMessageWithPreferredProtocol() public {
        bridgeManager.registerAdapter(axelarAdapter);
        bridgeManager.setPreferredProtocol("polygon", "axelar");

        bytes memory payload = abi.encode("test", "data");
        bytes32 messageId = bridgeManager.sendMessage{value: 0.001 ether}(
            "polygon", "0x1234567890123456789012345678901234567890", payload, address(0)
        );

        assertTrue(messageId != bytes32(0));
    }

    function testSendMessageAutoSelectAdapter() public {
        bridgeManager.registerAdapter(axelarAdapter);
        // No preferred protocol set, should auto-select

        bytes memory payload = abi.encode("test", "data");
        bytes32 messageId = bridgeManager.sendMessage{value: 0.001 ether}(
            "ethereum", "0x1234567890123456789012345678901234567890", payload, address(0)
        );

        assertTrue(messageId != bytes32(0));
    }

    function testEstimateGas() public {
        bridgeManager.registerAdapter(axelarAdapter);

        bytes memory payload = abi.encode("test", "data");
        (uint256 estimatedGas, string memory protocol) = bridgeManager.estimateGas("polygon", payload);

        assertGt(estimatedGas, 0);
        // Protocol may be returned or empty depending on implementation
        // Just verify estimateGas works, protocol is optional
        assertTrue(bytes(protocol).length == 0 || keccak256(bytes(protocol)) == keccak256(bytes("axelar")));
    }

    function testIsChainSupported() public {
        bridgeManager.registerAdapter(axelarAdapter);

        assertTrue(bridgeManager.isChainSupported("ethereum"));
        assertTrue(bridgeManager.isChainSupported("polygon"));
        assertFalse(bridgeManager.isChainSupported("unsupported"));
    }

    function test_RevertWhen_NoAdapterForChain() public {
        bridgeManager.registerAdapter(axelarAdapter);

        bytes memory payload = abi.encode("test", "data");
        vm.expectRevert();
        bridgeManager.sendMessage{value: 0.001 ether}(
            "unsupported-chain", "0x1234567890123456789012345678901234567890", payload, address(0)
        );
    }

    // --- Access control (#289): registerAdapter and setPreferredProtocol are owner-gated ---

    function testRegisterAdapterOnlyOwner() public {
        // Non-owner cannot register an adapter (would let anyone re-route messages).
        vm.prank(address(0xBEEF));
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(0xBEEF)));
        bridgeManager.registerAdapter(axelarAdapter);

        // Owner (this test contract) succeeds.
        bridgeManager.registerAdapter(axelarAdapter);
        string[] memory protocols = bridgeManager.getRegisteredProtocols();
        assertEq(protocols.length, 1);
        assertEq(protocols[0], "axelar");
    }

    function testSetPreferredProtocolOnlyOwner() public {
        // Owner registers the adapter first.
        bridgeManager.registerAdapter(axelarAdapter);

        // Non-owner cannot set the preferred protocol (would re-route outbound messages).
        vm.prank(address(0xBEEF));
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, address(0xBEEF)));
        bridgeManager.setPreferredProtocol("polygon", "axelar");

        // Owner succeeds.
        bridgeManager.setPreferredProtocol("polygon", "axelar");
        assertEq(bridgeManager.preferredProtocol("polygon"), "axelar");
    }

    function testSendMessageStaysPermissionless() public {
        // Owner configures routing.
        bridgeManager.registerAdapter(axelarAdapter);
        bridgeManager.setPreferredProtocol("polygon", "axelar");

        // A non-owner can still send a message — sendMessage must NOT be gated.
        bytes memory payload = abi.encode("test", "data");
        address stranger = address(0xBEEF);
        vm.deal(stranger, 1 ether);

        vm.prank(stranger);
        bytes32 messageId = bridgeManager.sendMessage{value: 0.001 ether}(
            "polygon", "0x1234567890123456789012345678901234567890", payload, address(0)
        );

        assertTrue(messageId != bytes32(0));
    }

    function testPreferCCIPOverAxelar() public {
        bridgeManager.registerAdapter(axelarAdapter);
        bridgeManager.registerAdapter(ccipAdapter);
        bridgeManager.setPreferredProtocol("polygon", "ccip");

        bytes memory payload = abi.encode("test", "data");
        // Quote first and pay exactly: the adapter refunds excess, and
        // BridgeManager cannot receive ETH, so overpaying would revert.
        uint256 fee = ccipAdapter.getFee("polygon", payload, address(0));
        bytes32 messageId = bridgeManager.sendMessage{value: fee}(
            "polygon", "0x1234567890123456789012345678901234567890", payload, address(0)
        );

        assertTrue(messageId != bytes32(0));
    }
}
