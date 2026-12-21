# Known-flaw regression tests

These tests reproduce the design flaws of the original vault (`CrossChainVault`,
`CrossChainVaultBase`, `VaultFactory`, `BridgeManager`), issue #330. Read this if you are
changing those contracts or building their replacement (#331).

```bash
cd contracts/cross-chain
forge test --match-path 'test/regression/*' -vv
```

## How a known-flaw test works

Each test builds a scenario with concrete numbers, computes whether the **correct** property
holds, and passes it to `RegressionBase._assertKnownFlaw(flaw, correctPropertyHolds)`.

| Old code | Test result | Log |
|---|---|---|
| Flaw still present | passes | `KNOWN FLAW reproduced on the original vault (#330): <flaw>` |
| Flaw gone (code fixed or changed) | **fails** | `Flaw no longer reproduces, update #330/#331` |

So the flaws are expected failures that stay visible: the tests run in every `forge test`,
their names start with `test_KnownFlaw_`, and CI lists them in the job summary. The new
lending contract (#331) reuses each scenario with the property asserted to hold.

## The flaws

| # | Flaw | Test |
|---|---|---|
| 1 | Borrow limit equals the liquidation threshold: a 0.1% move liquidates a max borrow | `BorrowLimitEqualsLiquidationThreshold.t.sol` |
| 2 | Debt stored as a USD snapshot: a doubled borrowed asset leaves health at 128 instead of 64 | `DebtIsUsdSnapshot.t.sol` |
| 3a | Suppliers earn no interest: 225 USDC of interest paid, supplier claim stays 10,000 | `SupplierInterestAndLiquidityUnderflow.t.sol` |
| 3b | Interest pushes `totalBorrowed` above `totalDeposited`; the next borrow panics | `SupplierInterestAndLiquidityUnderflow.t.sol` |
| 4a | Native ETH collateral cannot be liquidated at health factor 64 | `NativeEthCollateral.t.sol` |
| 4b | `borrowETH` pays out other users' collateral, so a debt-free depositor cannot withdraw | `NativeEthCollateral.t.sol` |
| 4c | `borrowETH` charges no interest over a year | `NativeEthCollateral.t.sol` |
| 5 | `VaultFactory` wires the price oracle to the CCIP router and the rate model to `0x80` | `VaultFactoryConstructorMismatch.t.sol` |
| 6 | Anyone can make the protocol's adapter send a forged collateral credit | `BridgeManagerOpenSendMessage.t.sol` |

`RegressionBase.sol` holds the shared setup and a price-oracle test double with no staleness
logic: these tests isolate accounting, and oracle failure modes belong to #332.
