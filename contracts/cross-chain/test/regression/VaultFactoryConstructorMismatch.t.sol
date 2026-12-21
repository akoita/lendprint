// SPDX-License-Identifier: MIT
pragma solidity ^0.8.30;

import {RegressionBase} from "./RegressionBase.sol";
import {CrossChainVault} from "../../src/CrossChainVault.sol";
import {VaultFactory} from "../../src/VaultFactory.sol";

/// @title Flaw 5: `VaultFactory` deploys the vault with mismatched constructor arguments (#330)
/// @notice `deployVault` (line 28) encodes `(bridgeManager, axelarGateway, ccipRouter, string[])`
///         but `CrossChainVault`'s constructor takes `(gateway, gasService, priceOracle,
///         interestRateModel)`. The deploy does not revert: every argument lands in the wrong
///         slot and the interest rate model becomes the ABI offset of the string array.
contract VaultFactoryConstructorMismatchTest is RegressionBase {
    function test_KnownFlaw_FactoryWiresVaultToWrongContracts() public {
        VaultFactory factory = new VaultFactory();
        address bridgeManager = makeAddr("bridgeManager");
        address axelarGateway = makeAddr("axelarGateway");
        address ccipRouter = makeAddr("ccipRouter");
        string[] memory chains = new string[](1);
        chains[0] = "ethereum-sepolia";

        CrossChainVault deployed =
            CrossChainVault(payable(factory.deployVault(bridgeManager, axelarGateway, ccipRouter, chains, bytes32(0))));

        // What the vault was actually wired to.
        assertEq(address(deployed.gateway()), bridgeManager, "gateway slot got the bridge manager");
        assertEq(address(deployed.gasService()), axelarGateway, "gas service slot got the Axelar gateway");
        assertEq(address(deployed.priceOracle()), ccipRouter, "price oracle slot got the CCIP router");
        assertEq(address(deployed.interestRateModel()), address(0x80), "rate model is the string[] offset");

        // Correct behaviour: the factory passes the arguments the constructor declares.
        bool wiredCorrectly = address(deployed.gateway()) == axelarGateway;
        _assertKnownFlaw("VaultFactory constructor argument mismatch", wiredCorrectly);
    }
}
