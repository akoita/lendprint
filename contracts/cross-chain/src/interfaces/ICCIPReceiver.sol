// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

/// @notice CCIP inbound message types (Any2EVM). Mirrors Chainlink's Client library
///         for the receive side. File-scoped `Client` — does not clash with the
///         outbound `Client` in CCIPAdapter.sol (never imported together). (#290)
library Client {
    struct EVMTokenAmount {
        address token;
        uint256 amount;
    }

    struct Any2EVMMessage {
        bytes32 messageId; // CCIP message id
        uint64 sourceChainSelector; // source chain
        bytes sender; // abi.encode(sender address) on EVM
        bytes data; // payload
        EVMTokenAmount[] destTokenAmounts;
    }
}

/// @notice The receiver interface CCIP routers call on delivery.
interface IAny2EVMMessageReceiver {
    function ccipReceive(Client.Any2EVMMessage calldata message) external;
}
