// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

/// @notice The subset of Chainlink CCIP's `Client` library and router interface this example uses.
library CCIPClient {
    struct EVMTokenAmount {
        address token;
        uint256 amount;
    }

    /// Message as delivered on the destination chain.
    struct Any2EVMMessage {
        bytes32 messageId;
        uint64 sourceChainSelector;
        bytes sender; // abi.encode(address)
        bytes data;
        EVMTokenAmount[] destTokenAmounts;
    }

    /// Message as submitted on the source chain.
    struct EVM2AnyMessage {
        bytes receiver; // abi.encode(address)
        bytes data;
        EVMTokenAmount[] tokenAmounts;
        address feeToken; // address(0): pay in native
        bytes extraArgs;
    }
}

interface ICCIPRouter {
    function getFee(uint64 destinationChainSelector, CCIPClient.EVM2AnyMessage calldata message)
        external
        view
        returns (uint256);

    function ccipSend(uint64 destinationChainSelector, CCIPClient.EVM2AnyMessage calldata message)
        external
        payable
        returns (bytes32);
}
