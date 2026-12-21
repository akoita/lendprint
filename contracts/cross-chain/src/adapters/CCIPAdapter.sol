// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

import {IBridgeAdapter} from "cross-chain/interfaces/IBridgeAdapter.sol";
import {StringAddressUtils} from "cross-chain/interfaces/IAxelarInterfaces.sol";
import {BridgeManaged} from "cross-chain/base/BridgeManaged.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// @notice CCIP Client library
library Client {
    struct EVMTokenAmount {
        address token; // token address on the local chain
        uint256 amount; // Amount of tokens
    }

    struct EVM2AnyMessage {
        bytes receiver; // abi.encodePacked(receiver address)
        bytes data; // Data payload
        EVMTokenAmount[] tokenAmounts; // Token transfers
        address feeToken; // Address of feeToken. address(0) means you will send msg.value.
        bytes extraArgs; // Populate this with _buildExtraArgs()
    }
}

/// @notice Chainlink CCIP Router interface
interface IRouterClient {
    function ccipSend(uint64 destinationChainSelector, Client.EVM2AnyMessage calldata message)
        external
        payable
        returns (bytes32 messageId);

    function getFee(uint64 destinationChainSelector, Client.EVM2AnyMessage calldata message)
        external
        view
        returns (uint256 fee);
}

/// @title CCIPAdapter
/// @notice Bridge adapter for Chainlink CCIP (Cross-Chain Interoperability Protocol)
/// @dev Implements IBridgeAdapter for Chainlink CCIP. Fees are paid in LINK when
///      the caller passes the LINK token as `gasToken` and the adapter holds
///      enough LINK (pre-funded), otherwise in native token from msg.value.
///      Excess native value is refunded to the caller; a failed refund reverts
///      the send, so callers should quote via getFee() and pay exactly.
contract CCIPAdapter is IBridgeAdapter, BridgeManaged {
    using StringAddressUtils for string;

    /// @dev CCIP EVMExtraArgsV2 tag — bytes4(keccak256("CCIP EVMExtraArgsV2")).
    ///      v1.5+ lanes require V2 args with the out-of-order-execution flag.
    bytes4 internal constant EVM_EXTRA_ARGS_V2_TAG = 0x181dcf10;

    /// @dev Destination-side execution gas. Vault operations simulated at ~144k.
    uint256 public constant DESTINATION_GAS_LIMIT = 200_000;

    IRouterClient public immutable router;
    /// @notice LINK token used for fee payment; address(0) disables the LINK path.
    IERC20 public immutable linkToken;

    mapping(uint64 => string) public chainSelectorToName;
    mapping(string => uint64) public chainNameToSelector;
    string[] public supportedChains;

    event MessageSent(
        uint64 destinationChainSelector, address destinationAddress, bytes32 messageId, address feeToken, uint256 fee
    );

    /// @notice Constructor for CCIPAdapter
    /// @param _bridgeManager BridgeManager allowed to call sendMessage (#291)
    /// @param _router Chainlink CCIP Router address
    /// @param _linkToken LINK token address on this chain (address(0) = native fees only)
    /// @param _chainSelectors Array of chain selectors (use CCIPChainSelectors.testnetConfig())
    /// @param _chainNames Array of chain names corresponding to selectors
    constructor(
        address _bridgeManager,
        address _router,
        address _linkToken,
        uint64[] memory _chainSelectors,
        string[] memory _chainNames
    ) BridgeManaged(_bridgeManager) {
        require(_chainSelectors.length == _chainNames.length, "Mismatched arrays");

        router = IRouterClient(_router);
        linkToken = IERC20(_linkToken);

        for (uint256 i = 0; i < _chainSelectors.length; i++) {
            chainSelectorToName[_chainSelectors[i]] = _chainNames[i];
            chainNameToSelector[_chainNames[i]] = _chainSelectors[i];
            supportedChains.push(_chainNames[i]);
        }
    }

    /// @inheritdoc IBridgeAdapter
    /// @dev SECURITY (#291): onlyBridgeManager — the adapter can hold pre-funded LINK,
    ///      so an unpermissioned sendMessage would let any caller drain it via junk
    ///      messages (F4 of the bridge threat-model ADR, #278).
    function sendMessage(
        string memory destinationChain,
        string memory destinationAddress,
        bytes memory payload,
        address gasToken
    ) external payable onlyBridgeManager returns (bytes32 messageId) {
        require(isChainSupported(destinationChain), "Unsupported destination chain");

        uint64 destinationChainSelector = chainNameToSelector[destinationChain];
        address destination = destinationAddress.toAddress();

        // LINK path: requested via gasToken and covered by the adapter's balance
        if (gasToken != address(0) && gasToken == address(linkToken)) {
            Client.EVM2AnyMessage memory linkMessage = _buildMessage(destination, payload, address(linkToken));
            uint256 linkFee = router.getFee(destinationChainSelector, linkMessage);

            if (linkToken.balanceOf(address(this)) >= linkFee) {
                require(linkToken.approve(address(router), linkFee), "LINK approve failed");
                messageId = router.ccipSend(destinationChainSelector, linkMessage);
                emit MessageSent(destinationChainSelector, destination, messageId, address(linkToken), linkFee);
                _refund(msg.value); // any native sent alongside is returned untouched
                return messageId;
            }
            // Insufficient LINK: fall through to the native path (#46 acceptance)
        }

        // Native path: forward exactly the quoted fee, refund the excess
        Client.EVM2AnyMessage memory message = _buildMessage(destination, payload, address(0));
        uint256 fee = router.getFee(destinationChainSelector, message);
        require(msg.value >= fee, "Insufficient native fee");

        messageId = router.ccipSend{value: fee}(destinationChainSelector, message);
        emit MessageSent(destinationChainSelector, destination, messageId, address(0), fee);
        _refund(msg.value - fee);
        return messageId;
    }

    /// @notice Quote the CCIP fee for a message as sendMessage would send it.
    /// @param destinationChain Destination chain name
    /// @param payload Message payload
    /// @param feeToken address(0) for native quotes, the LINK token for LINK quotes
    function getFee(string memory destinationChain, bytes memory payload, address feeToken)
        public
        view
        returns (uint256 fee)
    {
        require(isChainSupported(destinationChain), "Unsupported destination chain");
        require(feeToken == address(0) || feeToken == address(linkToken), "Unsupported fee token");

        // Placeholder destination — CCIP fees do not depend on the receiver value
        Client.EVM2AnyMessage memory message =
            _buildMessage(address(0x1111111111111111111111111111111111111111), payload, feeToken);
        return router.getFee(chainNameToSelector[destinationChain], message);
    }

    /// @inheritdoc IBridgeAdapter
    /// @dev Quotes the exact message shape sendMessage sends (native path). The
    ///      previous implementation quoted different extraArgs than it sent, so
    ///      estimates never matched actual fees.
    function estimateGas(string memory destinationChain, bytes memory payload)
        external
        view
        returns (uint256 estimatedGas)
    {
        return getFee(destinationChain, payload, address(0));
    }

    /// @inheritdoc IBridgeAdapter
    function getProtocolName() external pure returns (string memory) {
        return "ccip";
    }

    /// @inheritdoc IBridgeAdapter
    function isChainSupported(string memory chainName) public view returns (bool) {
        return chainNameToSelector[chainName] != 0;
    }

    /// @inheritdoc IBridgeAdapter
    function getSupportedChains() external view returns (string[] memory) {
        return supportedChains;
    }

    /// @dev Builds the one true message shape — send and quote must never diverge.
    function _buildMessage(address destination, bytes memory payload, address feeToken)
        internal
        pure
        returns (Client.EVM2AnyMessage memory)
    {
        return Client.EVM2AnyMessage({
            receiver: abi.encodePacked(destination), // CCIP expects packed 20 bytes, not abi.encode
            data: payload,
            tokenAmounts: new Client.EVMTokenAmount[](0),
            feeToken: feeToken,
            extraArgs: abi.encodePacked(EVM_EXTRA_ARGS_V2_TAG, abi.encode(DESTINATION_GAS_LIMIT, true))
        });
    }

    /// @dev Refund excess native value; revert rather than strand or silently keep it.
    function _refund(uint256 amount) internal {
        if (amount == 0) return;
        (bool ok,) = msg.sender.call{value: amount}("");
        require(ok, "Refund failed");
    }
}
