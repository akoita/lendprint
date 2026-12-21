---
name: contract-security-review
description: |
  Adversarial review pass over a contract change: invariants, reentrancy, oracle manipulation
  and staleness, liquidation edges, cross-chain replay/spoofing, access control. Use before
  opening any PR that touches contracts/. Do NOT claim an external audit — there has been none.
version: 1.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---

# Contract security review

For any change under `contracts/`, before opening the PR:

1. **Invariants still green:** `forge test --match-path '*invariant*'` — vault accounting is
   the thing most worth protecting.
2. **Think in attack classes,** and say which you considered in the PR:
   - reentrancy on external calls / adapter callbacks
   - oracle manipulation + **stale prices** (is staleness checked?)
   - liquidation edge cases (health factor exactly at threshold, dust, self-liquidation)
   - cross-chain message replay / spoofed source chain / adapter trust assumptions
   - access control on privileged setters
3. **Add a fuzz or invariant case** for the property you're relying on — not just a unit test.
4. **Gas:** `forge test --gas-report` if you touched a hot path.
   - cross-chain (only `src/examples/ccip/`): check sender, source chain and replay
     against `docs/02_Architecture/architecture/ADR-CROSS-CHAIN-SCOPE.md`; the old
     bridge threat model shows what goes wrong when they are missing.
5. **Never claim an audit.** This repo has had no external audit; real funds are out of
   scope until it does.
