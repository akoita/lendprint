// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import "forge-std/Test.sol";
import "../src/CrossChainVaultBase.sol";
import "./mocks/MockAxelarGateway.sol";
import "@openzeppelin/contracts/access/Ownable.sol";

/// @title CrossChainVaultInboundTest
/// @notice Security tests for the inbound Axelar message path (#288).
///         Verifies that `_execute` enforces a trusted-remote allowlist (F1)
///         and command-id replay protection (F6) before crediting collateral.
/// @dev Uses a REAL MockAxelarGateway so the external `execute()` entrypoint
///      drives `_execute` end-to-end. This suite deliberately has its own setUp
///      wiring a live gateway (unlike CrossChainVaultBase.t.sol, which wires a
///      bare address because none of its tests call execute()).
contract CrossChainVaultInboundTest is Test {
    CrossChainVaultBase public vault;
    MockAxelarGateway public gateway;

    address public owner = address(this);
    address public attacker = address(0xBAD);

    // Dummy dependencies: _execute only does bookkeeping, so oracle/gasService/
    // rateModel are never called on this path — non-zero addresses suffice.
    address public mockGasService = address(0x8888);
    address public mockOracle = address(0x7777);
    address public mockRateModel = address(0x6666);

    // A known sibling vault on a connected chain.
    string public constant TRUSTED_CHAIN = "ethereum-sepolia";
    string public constant TRUSTED_ADDRESS = "0x00000000000000000000000000000000000000A1";
    string public constant EVIL_ADDRESS = "0x00000000000000000000000000000000000000Ba";

    address public user = address(0x1234);
    address public token = address(0xCAFE);
    uint256 public constant AMOUNT = 1_000e18;

    event CrossChainDeposit(string sourceChain, address indexed user, address indexed token, uint256 amount);
    event TrustedRemoteSet(string sourceChain, string sourceAddress, bool trusted);

    function setUp() public {
        gateway = new MockAxelarGateway();
        vault = new CrossChainVaultBase(address(gateway), mockGasService, mockOracle, mockRateModel);
    }

    function _payload() internal view returns (bytes memory) {
        return abi.encode(user, token, AMOUNT);
    }

    function _deposited() internal view returns (uint256 deposited) {
        (deposited,,,) = vault.getUserTokenCollateral(user, token);
    }

    // --- Trust allowlist (F1) ---

    function testUntrustedSourceReverts() public {
        // No trusted remote configured -> inbound message must be rejected.
        vm.expectRevert("Untrusted source");
        vault.execute(bytes32(uint256(1)), TRUSTED_CHAIN, EVIL_ADDRESS, _payload());

        assertEq(_deposited(), 0, "no collateral should be credited");
        assertEq(vault.totalDeposited(token), 0, "totalDeposited must stay zero");
    }

    function testTrustedSourceCredits() public {
        vault.setTrustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);

        vm.expectEmit(true, true, false, true);
        emit CrossChainDeposit(TRUSTED_CHAIN, user, token, AMOUNT);
        vault.execute(bytes32(uint256(1)), TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());

        assertEq(_deposited(), AMOUNT, "collateral credited");
        assertEq(vault.totalDeposited(token), AMOUNT, "totalDeposited updated");
        assertTrue(vault.processedCommands(bytes32(uint256(1))), "command marked processed");
    }

    // --- Replay protection (F6) ---

    function testReplayReverts() public {
        vault.setTrustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);

        bytes32 commandId = bytes32(uint256(42));
        vault.execute(commandId, TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());

        vm.expectRevert("Command already processed");
        vault.execute(commandId, TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());

        // Credited exactly once, not twice.
        assertEq(_deposited(), AMOUNT, "collateral credited exactly once");
        assertEq(vault.totalDeposited(token), AMOUNT, "totalDeposited credited exactly once");
    }

    function testDifferentCommandIdsBothProcess() public {
        vault.setTrustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);

        vault.execute(bytes32(uint256(1)), TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());
        vault.execute(bytes32(uint256(2)), TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());

        // The guard keys on commandId, not a blanket lock — both credit.
        assertEq(_deposited(), AMOUNT * 2, "both distinct commands credit");
        assertEq(vault.totalDeposited(token), AMOUNT * 2, "totalDeposited reflects both");
    }

    // --- Access control on the setter ---

    function testSetTrustedRemoteOnlyOwner() public {
        vm.prank(attacker);
        vm.expectRevert(abi.encodeWithSelector(Ownable.OwnableUnauthorizedAccount.selector, attacker));
        vault.setTrustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);

        assertFalse(vault.trustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS), "mapping unchanged by attacker");

        // Owner succeeds and flips the mapping.
        vm.expectEmit(false, false, false, true);
        emit TrustedRemoteSet(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);
        vault.setTrustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);
        assertTrue(vault.trustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS), "owner flipped mapping on");
    }

    function testUntrustedThenTrusted() public {
        // Same source: rejected while untrusted, accepted after the owner allowlists it.
        vm.expectRevert("Untrusted source");
        vault.execute(bytes32(uint256(7)), TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());
        assertEq(_deposited(), 0, "no credit while untrusted");

        vault.setTrustedRemote(TRUSTED_CHAIN, TRUSTED_ADDRESS, true);

        vault.execute(bytes32(uint256(7)), TRUSTED_CHAIN, TRUSTED_ADDRESS, _payload());
        assertEq(_deposited(), AMOUNT, "credited once allowlisted");
    }
}
