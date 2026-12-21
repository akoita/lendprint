// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
// Inbound CCIP types, aliased to avoid clashing with this file's outbound `Client` (#290).
import {Client as CCIPInbound, IAny2EVMMessageReceiver} from "cross-chain/interfaces/ICCIPReceiver.sol";

/// @notice CCIP Client library (matches CCIPAdapter.sol)
library Client {
    struct EVMTokenAmount {
        address token;
        uint256 amount;
    }

    struct EVM2AnyMessage {
        bytes receiver;
        bytes data;
        EVMTokenAmount[] tokenAmounts;
        address feeToken;
        bytes extraArgs;
    }
}

/// @title MockCCIPRouter
/// @notice Mock of the Chainlink CCIP Router replicating its FEE behaviour:
///         - feeToken == address(0): fee must arrive as msg.value
///         - feeToken == ERC20: fee is pulled via transferFrom (sender must approve)
///         Records the last message so tests can assert on what was actually sent.
contract MockCCIPRouter {
    mapping(bytes32 => bool) public sentMessages;

    // Last-message recording for assertions
    uint64 public lastSelector;
    bytes public lastReceiver;
    bytes public lastData;
    address public lastFeeToken;
    bytes public lastExtraArgs;
    uint256 public lastValue;

    event MessageSent(
        bytes32 indexed messageId, uint64 destinationChainSelector, address indexed sender, bytes data, uint256 value
    );

    /// @notice Send a message via CCIP (matches IRouterClient interface)
    function ccipSend(uint64 destinationChainSelector, Client.EVM2AnyMessage calldata message)
        external
        payable
        returns (bytes32 messageId)
    {
        uint256 fee = getFee(destinationChainSelector, message);
        if (message.feeToken == address(0)) {
            require(msg.value >= fee, "MockCCIPRouter: insufficient native fee");
        } else {
            // Real router pulls the fee token from the caller — approval required.
            IERC20(message.feeToken).transferFrom(msg.sender, address(this), fee);
        }

        lastSelector = destinationChainSelector;
        lastReceiver = message.receiver;
        lastData = message.data;
        lastFeeToken = message.feeToken;
        lastExtraArgs = message.extraArgs;
        lastValue = msg.value;

        messageId = keccak256(
            abi.encodePacked(block.timestamp, block.number, destinationChainSelector, message.receiver, message.data)
        );
        sentMessages[messageId] = true;
        emit MessageSent(messageId, destinationChainSelector, msg.sender, message.data, msg.value);
        return messageId;
    }

    /// @notice Get fee for sending a message (matches IRouterClient interface)
    function getFee(
        uint64,
        /* destinationChainSelector */
        Client.EVM2AnyMessage calldata message
    )
        public
        pure
        returns (uint256 fee)
    {
        // Deterministic fee based on payload size
        return 0.001 ether + (message.data.length * 100);
    }

    /// @notice Inbound delivery helper: calls ccipReceive AS the router (msg.sender == this mock),
    ///         so tests exercise the real `onlyRouter` gate. (#290)
    function deliver(address receiver, CCIPInbound.Any2EVMMessage calldata message) external {
        IAny2EVMMessageReceiver(receiver).ccipReceive(message);
    }
}
