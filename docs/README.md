# Documentation index

For a reader of the current code. Start with the [README](../README.md) for what the
repository is. The original contracts, which this code replaces, are on the
`v0-breadth-archive` branch.

| I want to… | Read |
|---|---|
| Know where the project is going, and whether a change fits | [Vision](01_Foundation/VISION.md), [strategy](01_Foundation/STRATEGY.md), [roadmap](01_Foundation/ROADMAP.md) |
| Know what works today | [features/README.md](features/README.md), one page per feature with a status |
| Read the lending design | [Lending core](02_Architecture/architecture/LENDING_CORE.md), then [`contracts/cross-chain/`](../contracts/cross-chain/) |
| Check security status | [../SECURITY.md](../SECURITY.md), the [risk desk threat model](02_Architecture/security/THREAT_MODEL.md) and the [analyst agent design](02_Architecture/architecture/ADR-ANALYST-AGENT.md), the [lending market formal specification](02_Architecture/security/FORMAL_SPECIFICATION.md), and the [self-audit of the original vault](02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md). No external audit exists |
| Run the stack locally | [Local development](04_Operations/local-development/README.md) and the `running-local-stack` skill |
| Cut a release | [Release runbook](04_Operations/operations/RELEASING.md) |
| Decide where a test goes | [Testing strategy](05_Processes/testing/README.md) |
| Work on the code | [../AGENTS.md](../AGENTS.md), the [documentation standards](05_Processes/DOCUMENTATION_STANDARDS.md) and the [coding guidelines](05_Processes/standards/coding-guidelines.md) |

## Contents

| Folder | Holds |
|---|---|
| [`features/`](features/) | The feature catalog: current state, built from code and tests |
| [`01_Foundation/`](01_Foundation/) | The [vision](01_Foundation/VISION.md), [strategy](01_Foundation/STRATEGY.md), [roadmap](01_Foundation/ROADMAP.md) |
| [`02_Architecture/`](02_Architecture/) | Vault spec, security reviews, and design analyses in `analysis/` (proposals, not built) |
| [`04_Operations/`](04_Operations/) | Local development and the release runbook. Cloud delivery lives in `fusion-prime-iac` |
| [`05_Processes/`](05_Processes/) | Testing strategy, documentation standards, pre-commit, dependency versions, coding guidelines |

Each roadmap milestone has a GitHub milestone of the same title, holding its issues.
