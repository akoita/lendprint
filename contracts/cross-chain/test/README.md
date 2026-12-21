# Cross-Chain Liquidity Tests

## Quick Start

```bash
# Run all tests (mocked, no RPC needed)
forge test

# Run with verbose output
forge test -vvv
```

## Test Suites

### 1. LiquidityRouter Tests (13 tests)

Tests the core routing logic, user preferences, and borrow planning.

```bash
forge test --match-contract LiquidityRouterTest -v
```

| Test | Description |
|------|-------------|
| `test_DefaultPreferencesAreConservative` | Default prefs disable cross-chain/external |
| `test_UserCanUpdatePreferences` | Users can enable sources and set limits |
| `test_GetQuotes_OnlyLocalByDefault` | Only local vault quoted by default |
| `test_GetQuotes_IncludesCrossChainWhenEnabled` | Cross-chain quotes after opt-in |
| `test_GenerateBorrowPlan_*` | Multi-source borrow planning |
| `test_BridgeAdapter_*` | Bridge adapter functionality |

### 2. External Protocol Mock Tests (3 tests)

Tests adapters with mocked Aave/Compound/Morpho contracts.

```bash
forge test --match-contract ExternalProtocolsMockTest -v
```

### 3. External Protocol Fork Tests (12 tests)

Tests against **real mainnet deployments** via fork.

```bash
# Requires RPC URL for Ethereum mainnet
forge test --match-contract ExternalProtocolsTest \
  --fork-url https://mainnet.infura.io/v3/YOUR_KEY -vvv
```

| Test | Verifies |
|------|----------|
| `test_Aave_GetAvailableLiquidity` | Real Aave pool liquidity |
| `test_Aave_GetCurrentAPY` | Live borrow rates |
| `test_Compound_GetAvailableLiquidity` | Real Compound supply |
| `test_CompareRates_USDC` | Rate comparison across protocols |

## Protocol Addresses (Mainnet)

| Protocol | Contract | Address |
|----------|----------|---------|
| Aave V3 Pool | Pool | `0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2` |
| Aave V3 Data Provider | PoolDataProvider | `0x7B4EB56E7CD4b454BA8ff71E4518426369a138a3` |
| Compound V3 | USDC Comet | `0xc3d688B66703497DAA19211EEdff47f25384cdc3` |
| Morpho Blue | Morpho | `0xBBBBBbbBBb9cC5e90e3b3Af64bdAF62C37EEFFCb` |

## Test Coverage

| Component | Tests | Coverage |
|-----------|-------|----------|
| LiquidityRouter | 13 | User prefs, quotes, planning |
| LocalVaultAdapter | 4 | Vault borrowing |
| BridgeAdapters | 6 | Cross-chain transfers |
| AaveV3Adapter | 5 | Aave integration |
| CompoundV3Adapter | 4 | Compound integration |
| MorphoAdapter | 0 | (Needs market setup) |
