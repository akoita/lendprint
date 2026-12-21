# Security Policy

## Status: no external audit — do not use with real funds

Lendprint is a **personal training project**, not a deployed product.
The contracts in `contracts/` have **never been audited by an external firm**.
Nothing here is deployed to a mainnet, and no real user funds
are or have been at risk.

**Do not deploy this code with real funds.**

The contracts on `main` are the isolated lending market (`contracts/cross-chain/src/lending/`)
and a small CCIP example (`contracts/cross-chain/src/examples/ccip/`). The original vault,
its bridge adapters and its four threat-model findings (all fixed before the
vault was retired) are on the `v0-breadth-archive` branch. Why it was retired, with a test per
finding: [self-audit of the original vault](docs/02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md).

## Reporting a vulnerability

Found something? Please report it privately rather than opening a public issue:

- **GitHub private vulnerability reporting** — preferred:
  [open a draft advisory](https://github.com/akoita/lendprint/security/advisories/new)
- Otherwise, email the maintainer via the address on the
  [GitHub profile](https://github.com/akoita).

Please include what you found, where (file/line or tx), and how to reproduce.
There is no bug-bounty programme — this is an unfunded personal project — but
findings are credited in the fix's PR unless you prefer otherwise.

**Expected response**: best effort, days not hours. Solo maintainer, part-time.

## Scope

| In scope | Out of scope |
|---|---|
| `contracts/` — the lending market, its oracle wrapper and rate model, the CCIP example | Anything requiring a deployed cloud environment (none exists — see below) |
| `src/riskdesk/` — the Python risk desk (on-chain reads, SQLite findings, webhook notifier) | Testnet-key or Anvil-default-key "leaks": Anvil keys are deterministic and public by design |
| The local stack (`docker compose`) | Dependency CVEs with no exploit path here — open a normal issue |
| | Third-party infrastructure (Chainlink feeds, CCIP) — report to them |

## What we already know

Being explicit, so you don't spend time on known ground:

- **No external audit**.
- **Nothing is deployed to a public network.** The lending market runs on local
  Anvil and in Foundry tests; the CCIP example runs on two local chains in CI.
- **No off-chain relayer or settlement pipeline exists on `main`.** Those
  services, and the fiat gateway, were removed when the project was cut down to its core.
- **No standing cloud infrastructure** — environments are ephemeral by policy
  (ADR-001 in [`fusion-prime-iac`](https://github.com/akoita/fusion-prime-iac)),
  so there is no live host to test against.

## Known dependency advisories

Checked on 2026-11-30 with `pip-audit` on the root project's
`uv export --locked --all-groups`. Each one needs a major upgrade. Nothing here is deployed, so
none of them is reachable from a public host.

| Where | Advisories | Why not fixed yet |
|---|---|---|
| Root project (`riskdesk` test group) | `pytest` 8.4.2 (PYSEC-2026-1845) | Test-only dependency; the fix is `pytest` 9 |

The risk desk's runtime dependencies (`httpx` and its
transitive packages) have none.

## Security practices in this repo

- **Adversarial review before any `contracts/` PR** — the
  `contract-security-review` skill: invariants green, attack classes named
  (reentrancy, oracle staleness, liquidation edges, cross-chain replay/spoofing,
  access control).
- **Test pyramid over the lending core**: unit, fuzz and stateful invariant suites, each
  invariant shown to fail when its bug is injected (`cd contracts/cross-chain && forge test`).
- **Static analysis**: Slither runs in CI on contract changes and fails the build on any
  finding not in the reviewed baseline (`contracts/cross-chain/SLITHER_BASELINE.md`).
- **Secrets**: `gitleaks` runs in pre-commit and in CI (`Repo Standards` job);
  its allowlist is `.gitleaks.toml`. Live credentials belong in a secret manager.
  Anvil's default keys appear in local tests and are intentionally public.
- **CI supply chain**: every GitHub Action is pinned to a commit SHA, and the CI
  workflow token is read-only.
- **Risk desk guardrails**: no signing key exists, network clients refuse every write
  method, only listed modules open a connection, and packages, images and agent plugins
  are pinned. `scripts/checks/check_guardrails.py` enforces it in CI; the
  [threat model](docs/02_Architecture/security/THREAT_MODEL.md) says what is left.
- **Honesty rules** (`AGENTS.md`): never claim ✅ COMPLETE for sandbox/mock
  behaviour; never claim an audit that does not exist.
