// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {Script} from "forge-std/Script.sol";
import {console2} from "forge-std/console2.sol";
import {BridgeManager} from "../src/BridgeManager.sol";
import {AxelarAdapter} from "../src/adapters/AxelarAdapter.sol";
import {CCIPAdapter} from "../src/adapters/CCIPAdapter.sol";
import {CCIPChainSelectors} from "../src/adapters/CCIPChainSelectors.sol";

/**
 * @title DeployBridgeV2
 * @notice Deploy the bridge stack (BridgeManager + Axelar/CCIP adapters) on a testnet.
 * @dev Chain selectors come from CCIPChainSelectors (single source of truth, #46).
 *      Supported chains: Ethereum Sepolia, Base Sepolia (flagship route, #47),
 *      Polygon Amoy (legacy Axelar route).
 *
 *      Infrastructure addresses below are from the official directories —
 *      RE-VERIFY both before broadcasting (#47):
 *        CCIP routers + LINK: https://docs.chain.link/ccip/directory/testnet
 *        Axelar gateway/gas service: https://docs.axelar.dev/resources/contract-addresses/testnet
 *
 * Usage (any supported chain, selected by --rpc-url):
 *   DEPLOYER_PRIVATE_KEY=0x... forge script script/DeployBridgeV2.s.sol:DeployBridgeV2 \
 *     --rpc-url <rpc> --broadcast -vvvv
 */
contract DeployBridgeV2 is Script {
    struct ChainConfig {
        string label; // human-readable network name for logs
        address axelarGateway;
        address axelarGasService;
        address ccipRouter;
        address linkToken;
    }

    struct DeploymentResult {
        address bridgeManager;
        address axelarAdapter;
        address ccipAdapter;
        uint256 chainId;
        string chainName;
    }

    function config(uint256 chainId) internal pure returns (ChainConfig memory) {
        if (chainId == 11155111) {
            return ChainConfig({
                label: "Ethereum Sepolia",
                axelarGateway: 0xe432150cce91c13a887f7D836923d5597adD8E31,
                axelarGasService: 0xbE406F0189A0B4cf3A05C286473D23791Dd44Cc6,
                ccipRouter: 0x0BF3dE8c5D3e8A2B34D2BEeB17ABfCeBaf363A59,
                linkToken: 0x779877A7B0D9E8603169DdbD7836e478b4624789
            });
        }
        if (chainId == 84532) {
            return ChainConfig({
                label: "Base Sepolia",
                axelarGateway: 0xe432150cce91c13a887f7D836923d5597adD8E31,
                axelarGasService: 0xbE406F0189A0B4cf3A05C286473D23791Dd44Cc6,
                ccipRouter: 0xD3b06cEbF099CE7DA4AcCf578aaebFDBd6e88a93,
                linkToken: 0xE4aB69C077896252FAFBD49EFD26B5D171A32410
            });
        }
        if (chainId == 80002) {
            return ChainConfig({
                label: "Polygon Amoy",
                axelarGateway: 0xe432150cce91c13a887f7D836923d5597adD8E31,
                axelarGasService: 0xbE406F0189A0B4cf3A05C286473D23791Dd44Cc6,
                ccipRouter: 0x9C32fCB86BF0f4a1A8921a9Fe46de3198bb884B2,
                linkToken: 0x0Fd9e8d3aF1aaee056EB9e802c3A762a667b1904
            });
        }
        revert("Unsupported chain");
    }

    function run() external returns (DeploymentResult memory result) {
        uint256 deployerPrivateKey = vm.envUint("DEPLOYER_PRIVATE_KEY");
        address deployer = vm.addr(deployerPrivateKey);
        uint256 chainId = block.chainid;
        ChainConfig memory cfg = config(chainId);

        console2.log("====================================");
        console2.log("Bridge V2 Deployment");
        console2.log("====================================");
        console2.log("Network:", cfg.label);
        console2.log("Deployer:", deployer);
        console2.log("Chain ID:", chainId);

        result.chainId = chainId;
        result.chainName = cfg.label;

        vm.startBroadcast(deployerPrivateKey);

        // BridgeManager
        BridgeManager bridgeManager = new BridgeManager();
        result.bridgeManager = address(bridgeManager);
        console2.log("BridgeManager:", result.bridgeManager);

        // AxelarAdapter — Axelar requires its own testnet chain-name vocabulary
        string[] memory axelarChains = new string[](3);
        axelarChains[0] = "ethereum-sepolia";
        axelarChains[1] = "polygon-sepolia";
        axelarChains[2] = "base-sepolia";
        AxelarAdapter axelarAdapter =
            new AxelarAdapter(address(bridgeManager), cfg.axelarGateway, cfg.axelarGasService, axelarChains);
        result.axelarAdapter = address(axelarAdapter);
        console2.log("AxelarAdapter:", result.axelarAdapter);

        // CCIPAdapter — canonical selectors + LINK fee support (#46)
        (uint64[] memory ccipSelectors, string[] memory ccipChains) = CCIPChainSelectors.testnetConfig();
        CCIPAdapter ccipAdapter =
            new CCIPAdapter(address(bridgeManager), cfg.ccipRouter, cfg.linkToken, ccipSelectors, ccipChains);
        result.ccipAdapter = address(ccipAdapter);
        console2.log("CCIPAdapter:", result.ccipAdapter);
        console2.log("  LINK token:", cfg.linkToken);

        // Register + route preferences.
        // NOTE the naming split: CCIP routes use simple names ("base", "ethereum"),
        // Axelar routes use Axelar testnet names ("polygon-sepolia"). The route
        // string passed to BridgeManager.sendMessage must match the vocabulary of
        // the preferred adapter for that route.
        bridgeManager.registerAdapter(axelarAdapter);
        bridgeManager.registerAdapter(ccipAdapter);

        // Flagship route (2026-07 strategy review): Sepolia <-> Base Sepolia via CCIP
        bridgeManager.setPreferredProtocol("base", "ccip");
        bridgeManager.setPreferredProtocol("ethereum", "ccip");
        // Legacy Axelar route kept for the Amoy deployment
        bridgeManager.setPreferredProtocol("polygon-sepolia", "axelar");
        bridgeManager.setPreferredProtocol("ethereum-sepolia", "axelar");

        vm.stopBroadcast();

        console2.log("");
        console2.log("Routes: base/ethereum -> ccip | *-sepolia -> axelar");
        console2.log("NEXT STEPS:");
        console2.log("1. Re-verify router/LINK addresses against the CCIP directory");
        console2.log("2. Fund the CCIPAdapter with testnet LINK (faucets.chain.link)");
        console2.log("3. Update frontend/service contract addresses");
        console2.log("4. Test the route matrix (#48): Sepolia <-> Base Sepolia first");
        return result;
    }
}
