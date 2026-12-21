# Features

What Lendprint does today, feature by feature, for reviewers, contributors and
agents. It is built from code and tests, not from plans. For what comes next, read the
[roadmap](../01_Foundation/ROADMAP.md).

| Feature | Status | Where it runs | Agent access | What it does |
| --- | --- | --- | --- | --- |
| [Risk desk](risk-monitoring.md) | partial | Host or local stack (CLI); reads Ethereum and Base | `riskdesk` CLI, JSON Schema, MCP server (stdio, read-only) | Answers three questions about a Morpho market, with evidence for every claim: what the [price](risk-monitoring/price.md) rests on, who [controls](risk-monitoring/control.md) the collateral, and whether lenders can [exit](risk-monitoring/exit.md). Publishes approved reports that anyone can re-verify |
| [Lending market](lending-market.md) | available | Foundry tests; local Anvil | Contract calls (`cast`, the exported ABI); no API or MCP tool | One isolated market: supply, borrow against collateral, repay, liquidate, with oracle checks and explicit bad debt |
| [Liquidations](liquidations.md) | partial | Foundry tests; local Anvil | Contract calls | Liquidate unhealthy lending-market positions; no off-chain liquidator |

Status is one of `available`, `partial` or `planned`. `available` means the feature
works where the "Where it runs" column says, proven by a test that runs in CI or in the
weekly deep run. `partial` means a surface, a runtime or the proof is missing; the
feature's page says which. No feature runs on a mainnet: the contracts have had no
external audit, and no cloud environment exists.

Update a row and its page in the same pull request as the change to the feature.

## Removed

These were part of the first, broad design and are no longer in the repository. Their
contracts are on the `v0-breadth-archive` branch, and the first design as a whole is public
at [`fusion-prime-core`](https://github.com/akoita/fusion-prime-core). The backend
services are not published.

- **Collateral vault:** replaced by the lending market. Its flaws are written up in the
  [self-audit](../02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md).
- **Cross-chain messaging and bridge adapters:** out of the core by
  [decision](../02_Architecture/architecture/ADR-CROSS-CHAIN-SCOPE.md); a small CCIP
  example still runs in CI.
- **External lending adapters** (Aave, Compound, Morpho).
- **Escrow payments, fiat gateway, identity and compliance:** the fiat gateway only ever
  ran against sandbox and test accounts.
- **Governance and staking.**
- **Developer platform:** the TypeScript SDK. The lending market's ABI stays in
  `contracts/abi/LendingMarket.json`, and the risk desk's JSON documents with their
  schema are the interface for programs.
- **Web app:** published reports are the interface.
