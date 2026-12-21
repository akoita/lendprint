// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Ownable} from "@openzeppelin/contracts/access/Ownable.sol";
import {CCIPClient, ICCIPRouter} from "./CCIPTypes.sol";

/// @title CreditMessenger
/// @notice EXAMPLE ONLY, not part of the lending core (docs/02_Architecture/architecture/ADR-CROSS-CHAIN-SCOPE.md). Carries one message type over
///         Chainlink CCIP: "credit `amount` to `account` on the destination chain", and shows
///         the checks a receiver must make before trusting a cross-chain message.
/// @dev The same contract is deployed on both chains. Inbound checks, in order:
///      1. the caller is the CCIP router;
///      2. the source chain and the sender on it are an allowlisted peer;
///      3. the message id has not been processed (replay);
///      4. the lane's rate limit has room;
///      5. the contract is not paused.
///      Outbound sending is limited to one authorised sender, so no public function can make
///      this contract emit a message.
contract CreditMessenger is Ownable {
    ICCIPRouter public immutable router;
    /// @notice The only address allowed to send credits (for example a collateral locker).
    address public immutable authorisedSender;
    /// @notice Maximum amount credited per lane per window.
    uint256 public immutable rateLimitPerWindow;
    uint256 public constant WINDOW = 1 hours;

    /// @notice Trusted messenger on each source chain (by CCIP chain selector).
    mapping(uint64 => address) public peers;
    mapping(bytes32 => bool) public processed;
    mapping(address => uint256) public credited;
    mapping(uint64 => uint256) public windowStart;
    mapping(uint64 => uint256) public usedInWindow;
    bool public paused;

    event CreditSent(bytes32 indexed messageId, uint64 indexed destinationChain, address account, uint256 amount);
    event CreditReceived(bytes32 indexed messageId, uint64 indexed sourceChain, address account, uint256 amount);
    event PeerSet(uint64 indexed chainSelector, address peer);
    event PausedSet(bool paused);

    error NotRouter(address caller);
    error NotAuthorisedSender(address caller);
    error UntrustedSource(uint64 chainSelector, address sender);
    error AlreadyProcessed(bytes32 messageId);
    error RateLimited(uint64 chainSelector, uint256 requested, uint256 available);
    error IsPaused();
    error NoPeer(uint64 chainSelector);

    constructor(ICCIPRouter router_, address authorisedSender_, uint256 rateLimitPerWindow_) Ownable(msg.sender) {
        router = router_;
        authorisedSender = authorisedSender_;
        rateLimitPerWindow = rateLimitPerWindow_;
    }

    /// @notice Allowlist the messenger deployed on `chainSelector`. address(0) removes it.
    function setPeer(uint64 chainSelector, address peer) external onlyOwner {
        peers[chainSelector] = peer;
        emit PeerSet(chainSelector, peer);
    }

    /// @notice Stop or resume both sending and receiving.
    function setPaused(bool paused_) external onlyOwner {
        paused = paused_;
        emit PausedSet(paused_);
    }

    /// @notice Send a credit to `account` on `destinationChain`, paying the CCIP fee in native.
    function sendCredit(uint64 destinationChain, address account, uint256 amount)
        external
        payable
        returns (bytes32 messageId)
    {
        if (msg.sender != authorisedSender) revert NotAuthorisedSender(msg.sender);
        if (paused) revert IsPaused();
        address peer = peers[destinationChain];
        if (peer == address(0)) revert NoPeer(destinationChain);

        CCIPClient.EVM2AnyMessage memory message = CCIPClient.EVM2AnyMessage({
            receiver: abi.encode(peer),
            data: abi.encode(account, amount),
            tokenAmounts: new CCIPClient.EVMTokenAmount[](0),
            feeToken: address(0),
            extraArgs: ""
        });
        messageId = router.ccipSend{value: msg.value}(destinationChain, message);
        emit CreditSent(messageId, destinationChain, account, amount);
    }

    /// @notice Called by the CCIP router to deliver a message.
    function ccipReceive(CCIPClient.Any2EVMMessage calldata message) external {
        if (msg.sender != address(router)) revert NotRouter(msg.sender);
        address sender = abi.decode(message.sender, (address));
        uint64 source = message.sourceChainSelector;
        if (sender == address(0) || peers[source] != sender) revert UntrustedSource(source, sender);
        if (processed[message.messageId]) revert AlreadyProcessed(message.messageId);
        if (paused) revert IsPaused();

        (address account, uint256 amount) = abi.decode(message.data, (address, uint256));
        _consumeRateLimit(source, amount);
        processed[message.messageId] = true;
        credited[account] += amount;
        emit CreditReceived(message.messageId, source, account, amount);
    }

    function _consumeRateLimit(uint64 source, uint256 amount) internal {
        if (block.timestamp >= windowStart[source] + WINDOW) {
            windowStart[source] = block.timestamp;
            usedInWindow[source] = 0;
        }
        uint256 available = rateLimitPerWindow - usedInWindow[source];
        if (amount > available) revert RateLimited(source, amount, available);
        usedInWindow[source] += amount;
    }
}
