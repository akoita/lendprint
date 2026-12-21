// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {CCIPClient, ICCIPRouter} from "cross-chain/examples/ccip/CCIPTypes.sol";
import {CreditMessenger} from "cross-chain/examples/ccip/CreditMessenger.sol";

/// @notice Test double of a CCIP router on one chain. `ccipSend` records the message; the test
///         then hands it to the destination chain's router with `deliver`, as the CCIP network
///         would. It does not model fees beyond accepting native value.
contract LocalCCIPRouter is ICCIPRouter {
    uint64 public immutable chainSelector;
    uint256 public nonce;
    CCIPClient.Any2EVMMessage internal _last;
    address public lastReceiver;
    uint64 public lastDestination;

    constructor(uint64 chainSelector_) {
        chainSelector = chainSelector_;
    }

    function getFee(uint64, CCIPClient.EVM2AnyMessage calldata) external pure returns (uint256) {
        return 0;
    }

    function ccipSend(uint64 destinationChainSelector, CCIPClient.EVM2AnyMessage calldata message)
        external
        payable
        returns (bytes32 messageId)
    {
        messageId = keccak256(abi.encode(chainSelector, destinationChainSelector, ++nonce, msg.sender, message.data));
        _last.messageId = messageId;
        _last.sourceChainSelector = chainSelector;
        _last.sender = abi.encode(msg.sender);
        _last.data = message.data;
        lastReceiver = abi.decode(message.receiver, (address));
        lastDestination = destinationChainSelector;
    }

    function lastMessage() external view returns (CCIPClient.Any2EVMMessage memory) {
        return _last;
    }

    function deliver(address receiver, CCIPClient.Any2EVMMessage calldata message) external {
        CreditMessenger(receiver).ccipReceive(message);
    }
}

/// @notice WF-01: a CCIP message from chain A credits chain B; wrong sender, wrong chain
///         and replay are rejected. Subclasses decide whether A and B are two real forks or two
///         simulated chains in one EVM.
abstract contract CreditMessengerScenarios is Test {
    uint64 internal constant CHAIN_A = 16015286601757825753; // Ethereum Sepolia selector
    uint64 internal constant CHAIN_B = 10344971235874465080; // Base Sepolia selector
    uint64 internal constant CHAIN_C = 3478487238524512106; // an unknown third chain

    LocalCCIPRouter internal routerA;
    LocalCCIPRouter internal routerB;
    CreditMessenger internal messengerA;
    CreditMessenger internal messengerB;
    address internal locker = makeAddr("locker");
    address internal alice = makeAddr("alice");

    function _onA() internal virtual;
    function _onB() internal virtual;

    function _deploy() internal {
        _onA();
        routerA = new LocalCCIPRouter(CHAIN_A);
        messengerA = new CreditMessenger(routerA, locker, 1_000e18);
        _onB();
        routerB = new LocalCCIPRouter(CHAIN_B);
        messengerB = new CreditMessenger(routerB, locker, 1_000e18);
        messengerB.setPeer(CHAIN_A, address(messengerA));
        _onA();
        messengerA.setPeer(CHAIN_B, address(messengerB));
    }

    /// Sends from A and returns the message as the network would deliver it on B.
    function _sendFromA(uint256 amount) internal returns (CCIPClient.Any2EVMMessage memory message) {
        _onA();
        vm.prank(locker);
        messengerA.sendCredit(CHAIN_B, alice, amount);
        message = routerA.lastMessage();
        assertEq(routerA.lastReceiver(), address(messengerB), "addressed to the peer on B");
    }

    function test_CreditArrivesOnOtherChain() public {
        CCIPClient.Any2EVMMessage memory message = _sendFromA(250e18);
        _onB();
        routerB.deliver(address(messengerB), message);
        assertEq(messengerB.credited(alice), 250e18);
        assertTrue(messengerB.processed(message.messageId));
    }

    function test_RevertWhen_Replayed() public {
        CCIPClient.Any2EVMMessage memory message = _sendFromA(250e18);
        _onB();
        routerB.deliver(address(messengerB), message);
        vm.expectRevert(abi.encodeWithSelector(CreditMessenger.AlreadyProcessed.selector, message.messageId));
        routerB.deliver(address(messengerB), message);
        assertEq(messengerB.credited(alice), 250e18, "credited once");
    }

    function test_RevertWhen_WrongSender() public {
        CCIPClient.Any2EVMMessage memory message = _sendFromA(250e18);
        address forger = makeAddr("forger");
        message.sender = abi.encode(forger);
        _onB();
        vm.expectRevert(abi.encodeWithSelector(CreditMessenger.UntrustedSource.selector, CHAIN_A, forger));
        routerB.deliver(address(messengerB), message);
    }

    function test_RevertWhen_WrongSourceChain() public {
        CCIPClient.Any2EVMMessage memory message = _sendFromA(250e18);
        message.sourceChainSelector = CHAIN_C; // the right sender address, on an untrusted chain
        _onB();
        vm.expectRevert(abi.encodeWithSelector(CreditMessenger.UntrustedSource.selector, CHAIN_C, address(messengerA)));
        routerB.deliver(address(messengerB), message);
    }

    function test_RevertWhen_NotDeliveredByRouter() public {
        CCIPClient.Any2EVMMessage memory message = _sendFromA(250e18);
        _onB();
        vm.expectRevert(abi.encodeWithSelector(CreditMessenger.NotRouter.selector, address(this)));
        messengerB.ccipReceive(message);
    }

    function test_RevertWhen_StrangerSends() public {
        _onA();
        address stranger = makeAddr("stranger");
        vm.prank(stranger);
        vm.expectRevert(abi.encodeWithSelector(CreditMessenger.NotAuthorisedSender.selector, stranger));
        messengerA.sendCredit(CHAIN_B, stranger, 1_000_000e18);
    }

    function test_RateLimitPerLane() public {
        CCIPClient.Any2EVMMessage memory first = _sendFromA(800e18);
        CCIPClient.Any2EVMMessage memory second = _sendFromA(300e18);
        _onB();
        routerB.deliver(address(messengerB), first);
        vm.expectRevert(abi.encodeWithSelector(CreditMessenger.RateLimited.selector, CHAIN_A, 300e18, 200e18));
        routerB.deliver(address(messengerB), second);

        vm.warp(block.timestamp + 1 hours);
        routerB.deliver(address(messengerB), second); // the CCIP network retries; next window has room
        assertEq(messengerB.credited(alice), 1_100e18);
    }

    function test_PauseStopsReceiving() public {
        CCIPClient.Any2EVMMessage memory message = _sendFromA(250e18);
        _onB();
        messengerB.setPaused(true);
        vm.expectRevert(CreditMessenger.IsPaused.selector);
        routerB.deliver(address(messengerB), message);
    }
}

/// @notice The scenarios with A and B as two simulated chains in one EVM. Runs in every
///         `forge test`.
contract CreditMessengerTest is CreditMessengerScenarios {
    function setUp() public {
        _deploy();
    }

    function _onA() internal override {}
    function _onB() internal override {}
}

/// @notice The scenarios on two real chain forks, as WF-01 requires. Needs two RPC endpoints,
///         normally two local Anvil chains:
///
///         anvil --port 8545 --chain-id 11155111 & anvil --port 8546 --chain-id 84532 &
///         CCIP_FORK_A_RPC=http://127.0.0.1:8545 CCIP_FORK_B_RPC=http://127.0.0.1:8546 \
///           forge test --match-contract CreditMessengerForkTest
///
///         Without both variables every test is reported as SKIPPED with the reason.
contract CreditMessengerForkTest is CreditMessengerScenarios {
    uint256 internal forkA;
    uint256 internal forkB;

    function setUp() public {
        string memory a = vm.envOr("CCIP_FORK_A_RPC", string(""));
        string memory b = vm.envOr("CCIP_FORK_B_RPC", string(""));
        if (bytes(a).length == 0 || bytes(b).length == 0) {
            vm.skip(true, "two-fork WF-01 test: set CCIP_FORK_A_RPC and CCIP_FORK_B_RPC to run it");
            return;
        }
        forkA = vm.createFork(a);
        forkB = vm.createFork(b);
        // vm.getChainId, not block.chainid: via_ir may reuse one chainid read across selectFork.
        _onA();
        uint256 chainA = vm.getChainId();
        _onB();
        assertTrue(vm.getChainId() != chainA, "the two forks must be different chains");
        _deploy();
    }

    function _onA() internal override {
        vm.selectFork(forkA);
    }

    function _onB() internal override {
        vm.selectFork(forkB);
    }
}
