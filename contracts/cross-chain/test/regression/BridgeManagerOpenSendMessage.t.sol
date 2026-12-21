// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {RegressionBase} from "./RegressionBase.sol";
import {BridgeManager} from "../../src/BridgeManager.sol";
import {AxelarAdapter} from "../../src/adapters/AxelarAdapter.sol";
import {MockAxelarGateway} from "../mocks/MockAxelarGateway.sol";
import {MockAxelarGasService} from "../mocks/MockAxelarGasService.sol";

/// @title Flaw 6: `BridgeManager.sendMessage` has no access control (#330)
/// @notice The adapters only accept calls from the manager (#291), but `sendMessage` (line 58)
///         is callable by anyone. Any address can therefore make the protocol's own adapter
///         emit an arbitrary payload, for example a forged "credit collateral" message, to any
///         destination. The destination sees the protocol's adapter as the sender.
contract BridgeManagerOpenSendMessageTest is RegressionBase {
    event ContractCall(address indexed sender, string destinationChain, string destinationAddress, bytes32 payloadHash);

    function test_KnownFlaw_AnyoneCanSendBridgeMessages() public {
        MockAxelarGateway gateway = new MockAxelarGateway();
        BridgeManager manager = new BridgeManager();
        string[] memory chains = new string[](1);
        chains[0] = "polygon";
        AxelarAdapter adapter =
            new AxelarAdapter(address(manager), address(gateway), address(new MockAxelarGasService()), chains);
        manager.registerAdapter(adapter);

        // A stranger builds the vault's inbound payload: credit 1,000,000 WETH to themselves.
        address stranger = makeAddr("stranger");
        bytes memory forgedCredit = abi.encode(stranger, address(weth), 1_000_000e18);
        string memory remoteVault = "0x1234567890123456789012345678901234567890";

        // The gateway sees the protocol's adapter as the caller.
        vm.expectEmit(true, false, false, true, address(gateway));
        emit ContractCall(address(adapter), "polygon-sepolia", remoteVault, keccak256(forgedCredit));

        bool strangerCouldSend = true;
        vm.prank(stranger);
        try manager.sendMessage("polygon", remoteVault, forgedCredit, address(0)) returns (bytes32 id) {
            assertTrue(id != bytes32(0), "message id issued to the stranger");
        } catch {
            strangerCouldSend = false;
        }

        // Correct behaviour: only an authorised caller can send a bridge message.
        _assertKnownFlaw("BridgeManager.sendMessage is open to anyone", !strangerCouldSend);
    }
}
