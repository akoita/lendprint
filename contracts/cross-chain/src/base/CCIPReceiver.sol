// SPDX-License-Identifier: Apache-2.0
pragma solidity ^0.8.30;

import {Client, IAny2EVMMessageReceiver} from "cross-chain/interfaces/ICCIPReceiver.sol";

/**
 * @title CCIPReceiver
 * @notice Base contract for contracts that want to receive cross-chain messages via Chainlink CCIP.
 * @dev The CCIP analogue of AxelarExecutable: the external `ccipReceive` is gated on the CCIP
 *      router (msg.sender) and delegates to `_ccipReceive`, which child contracts override.
 *
 *      The router is NOT a constructor param (the vault constructor is called at many sites);
 *      it is set post-deploy via `_setCCIPRouter`. Until set, `ccipReceive` reverts.
 */
abstract contract CCIPReceiver is IAny2EVMMessageReceiver {
    address public ccipRouter;

    error UnauthorizedRouter(address caller);

    modifier onlyRouter() {
        if (ccipRouter == address(0) || msg.sender != ccipRouter) revert UnauthorizedRouter(msg.sender);
        _;
    }

    function _setCCIPRouter(address router) internal {
        ccipRouter = router;
    }

    /// @notice External entrypoint called by the CCIP router on message delivery.
    /// @dev Gated on the router, then delegates to `_ccipReceive`.
    function ccipReceive(Client.Any2EVMMessage calldata message) external override onlyRouter {
        _ccipReceive(message);
    }

    /// @notice Internal handler to be overridden by child contracts.
    function _ccipReceive(Client.Any2EVMMessage calldata message) internal virtual;

    /// @notice ERC-165 — real deployments and tooling check this.
    function supportsInterface(bytes4 interfaceId) public pure virtual returns (bool) {
        return interfaceId == type(IAny2EVMMessageReceiver).interfaceId || interfaceId == 0x01ffc9a7;
    }
}
