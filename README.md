# Original contracts (archive)

This branch is a frozen snapshot of the contracts that
[Lendprint](https://github.com/akoita/lendprint)'s lending market replaced: the first
vault, its bridge adapters, and the escrow-era test suites around them. Nothing here is
maintained, deployed or safe to use.

It exists so that the
[self-audit of the original vault](https://github.com/akoita/lendprint/blob/main/docs/02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md)
can be checked: every finding there links to a line on this branch and to a test that
reproduces the flaw.

```bash
git submodule update --init --recursive
cd contracts/cross-chain
forge test --match-path 'test/regression/*' -vv   # each known flaw reproduces
```

Expected result: every `test_KnownFlaw_` test passes, which means the flaw is present.

| Path | What it is |
|---|---|
| `contracts/cross-chain/src/` | The reviewed contracts, unchanged |
| `contracts/cross-chain/test/regression/` | One test per known flaw |
| `contracts/cross-chain/test/`, `certora/` | The original suites, including the invariants and the specification the self-audit says could not fail |
| `.github/workflows/ci.yml` | The CI configuration of that time, kept as evidence. It is not expected to run here |

The files are as they were. Issue numbers in comments refer to a private tracker.
The first design as a whole is public at
[`fusion-prime-core`](https://github.com/akoita/fusion-prime-core).
