// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Test} from "forge-std/Test.sol";
import {WireCrossChain} from "../script/WireCrossChain.s.sol";
import {CrossChainVault} from "../src/CrossChainVault.sol";
import {CCIPChainSelectors} from "../src/adapters/CCIPChainSelectors.sol";

/// @notice Tests the cross-chain wiring script (#47): env -> vault setters, and
///         the network->selector mapping. The setters themselves are covered by
///         CrossChainVaultCCIPInbound.t.sol; here we prove the script drives them.
/// Exposes the script's internal network->selector mapping for a cheatcode-free
/// revert test (expectRevert misbehaves when many vm.env* calls precede the revert).
contract WireHarness is WireCrossChain {
    function sel(string calldata network) external pure returns (uint64) {
        return selectorFor(network);
    }
}

contract WireCrossChainTest is Test {
    WireCrossChain internal script;

    uint256 internal constant OWNER_PK = 0xA11CE;

    address internal gateway = address(0x1111); // AxelarExecutable only requires non-zero
    address internal gasService = address(0x2222);
    address internal oracle = address(0x3333);
    address internal rateModel = address(0x4444);

    function setUp() public {
        script = new WireCrossChain();
    }

    function _deployVaultOwnedBy(address owner) internal returns (CrossChainVault v) {
        vm.prank(owner);
        v = new CrossChainVault(gateway, gasService, oracle, rateModel);
    }

    function testWiresRouterAndSiblingAllowlist() public {
        address owner = vm.addr(OWNER_PK);
        CrossChainVault vault = _deployVaultOwnedBy(owner);
        address ccipRouter = address(0xC0DE);
        address siblingVault = address(0x5171B);

        vm.setEnv("PRIVATE_KEY", vm.toString(OWNER_PK));
        vm.setEnv("VAULT", vm.toString(address(vault)));
        vm.setEnv("CCIP_ROUTER", vm.toString(ccipRouter));
        vm.setEnv("SIBLING_VAULT", vm.toString(siblingVault));
        vm.setEnv("SIBLING_NETWORK", "base");

        script.run();

        assertEq(vault.ccipRouter(), ccipRouter, "CCIP router set");
        assertTrue(
            vault.trustedRemoteCCIP(CCIPChainSelectors.BASE_SEPOLIA, siblingVault),
            "sibling vault allowlisted for the Base selector"
        );
        // A different sender on the same selector must NOT be trusted.
        assertFalse(
            vault.trustedRemoteCCIP(CCIPChainSelectors.BASE_SEPOLIA, address(0xdead)), "only the sibling is trusted"
        );
    }

    function testSelectorMappingIsCorrect() public {
        // Exercised indirectly: wiring with SIBLING_NETWORK=ethereum keys on the
        // Sepolia selector, not Base.
        address owner = vm.addr(OWNER_PK);
        CrossChainVault vault = _deployVaultOwnedBy(owner);

        vm.setEnv("PRIVATE_KEY", vm.toString(OWNER_PK));
        vm.setEnv("VAULT", vm.toString(address(vault)));
        vm.setEnv("CCIP_ROUTER", vm.toString(address(0xC0DE)));
        vm.setEnv("SIBLING_VAULT", vm.toString(address(0x5171B)));
        vm.setEnv("SIBLING_NETWORK", "ethereum");

        script.run();

        assertTrue(vault.trustedRemoteCCIP(CCIPChainSelectors.ETHEREUM_SEPOLIA, address(0x5171B)), "ethereum selector");
        assertFalse(vault.trustedRemoteCCIP(CCIPChainSelectors.BASE_SEPOLIA, address(0x5171B)), "not base selector");
    }

    function testSelectorForKnownNetworks() public {
        WireHarness h = new WireHarness();
        assertEq(h.sel("ethereum"), CCIPChainSelectors.ETHEREUM_SEPOLIA);
        assertEq(h.sel("base"), CCIPChainSelectors.BASE_SEPOLIA);
        assertEq(h.sel("polygon"), CCIPChainSelectors.POLYGON_AMOY);
        assertEq(h.sel("arbitrum"), CCIPChainSelectors.ARBITRUM_SEPOLIA);
    }

    function testSelectorForRevertsOnUnknown() public {
        WireHarness h = new WireHarness();
        vm.expectRevert(bytes("Unknown SIBLING_NETWORK (use ethereum|base|polygon|arbitrum)"));
        h.sel("solana");
    }
}
