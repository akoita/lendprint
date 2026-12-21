// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

/// @notice Restricts privileged adapter entrypoints to the registered BridgeManager. (#291)
/// @dev The manager is set once at construction (adapters are deployed alongside their
///      manager). onlyBridgeManager gates fund-spending calls like sendMessage.
abstract contract BridgeManaged {
    address public immutable bridgeManager;

    error NotBridgeManager(address caller);

    constructor(address _bridgeManager) {
        require(_bridgeManager != address(0), "BridgeManaged: zero manager");
        bridgeManager = _bridgeManager;
    }

    modifier onlyBridgeManager() {
        if (msg.sender != bridgeManager) revert NotBridgeManager(msg.sender);
        _;
    }
}
