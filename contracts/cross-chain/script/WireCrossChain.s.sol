// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Script} from "forge-std/Script.sol";
import {console2} from "forge-std/console2.sol";
import {CrossChainVault} from "../src/CrossChainVault.sol";
import {CCIPChainSelectors} from "../src/adapters/CCIPChainSelectors.sol";

/**
 * @title WireCrossChain
 * @notice Post-deploy config that turns two independently-deployed vaults into a
 *         working CCIP round-trip (#47). Run ONCE PER CHAIN, after both chains'
 *         vaults + bridge stacks are deployed and their addresses are known.
 * @dev It sets, on the LOCAL vault:
 *        1. the CCIP router (so inbound ccipReceive is accepted from it), and
 *        2. the trusted-remote allowlist entry for the SIBLING vault
 *           (sourceChainSelector => sibling vault address), so a forged inbound
 *           message from anywhere else is rejected (F1/F3 in the threat model).
 *      The caller must be the vault owner (the deployer).
 *
 * Environment:
 *   PRIVATE_KEY          owner/deployer key
 *   VAULT                local vault address (this chain)
 *   CCIP_ROUTER          local chain's CCIP router (from the deployment registry)
 *   SIBLING_VAULT        the vault address on the OTHER chain
 *   SIBLING_NETWORK      the other chain's name: "ethereum" | "base" (maps to a
 *                        CCIP selector via CCIPChainSelectors)
 *
 * Usage (run on each side, swapping local/sibling):
 *   PRIVATE_KEY=0x.. VAULT=0x.. CCIP_ROUTER=0x.. SIBLING_VAULT=0x.. SIBLING_NETWORK=base \
 *     forge script script/WireCrossChain.s.sol:WireCrossChain --rpc-url <sepolia> --broadcast -vvv
 */
contract WireCrossChain is Script {
    function selectorFor(string memory network) internal pure returns (uint64) {
        bytes32 k = keccak256(bytes(network));
        if (k == keccak256("ethereum")) return CCIPChainSelectors.ETHEREUM_SEPOLIA;
        if (k == keccak256("base")) return CCIPChainSelectors.BASE_SEPOLIA;
        if (k == keccak256("polygon")) return CCIPChainSelectors.POLYGON_AMOY;
        if (k == keccak256("arbitrum")) return CCIPChainSelectors.ARBITRUM_SEPOLIA;
        revert("Unknown SIBLING_NETWORK (use ethereum|base|polygon|arbitrum)");
    }

    function run() external {
        uint256 pk = vm.envUint("PRIVATE_KEY");
        address vaultAddr = vm.envAddress("VAULT");
        address ccipRouter = vm.envAddress("CCIP_ROUTER");
        address siblingVault = vm.envAddress("SIBLING_VAULT");
        string memory siblingNetwork = vm.envString("SIBLING_NETWORK");
        uint64 siblingSelector = selectorFor(siblingNetwork);

        console2.log("WireCrossChain");
        console2.log("  local vault :", vaultAddr);
        console2.log("  ccip router :", ccipRouter);
        console2.log("  sibling     :", siblingVault);
        console2.log("  sibling net :", siblingNetwork);
        console2.log("  sibling sel :", siblingSelector);

        CrossChainVault vault = CrossChainVault(payable(vaultAddr));

        vm.startBroadcast(pk);
        vault.setCCIPRouter(ccipRouter);
        vault.setTrustedRemoteCCIP(siblingSelector, siblingVault, true);
        vm.stopBroadcast();

        console2.log("Wired: CCIP router set + sibling vault allowlisted for its selector.");
        console2.log("NEXT: run this again on the OTHER chain with local/sibling swapped.");
    }
}
