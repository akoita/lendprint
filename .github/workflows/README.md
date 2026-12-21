# GitHub Actions workflows

For a contributor who needs to know what runs on a pull request, a tag, or a manual dispatch.
Four workflows exist. None of them creates cloud resources: cloud delivery lives in
[`fusion-prime-iac`](https://github.com/akoita/fusion-prime-iac) (ADR-001).

| Workflow | Trigger | What it does |
|---|---|---|
| [`ci.yml`](ci.yml) | Pull request to `main`, manual dispatch | Repo standards on every run; contracts with Slither, risk desk (lint, types, Bandit, guards, tests) and local stack only for changed paths. `status` aggregates them. A manual run executes every suite. |
| [`release.yml`](release.yml) | `v*.*.*` tag, manual dispatch | Builds contract ABIs, then creates a GitHub release with them. |
| [`contracts-nightly.yml`](contracts-nightly.yml) | Mondays at 03:17 UTC, manual dispatch | Runs the lending core's invariant and fuzz tests at the deeper `nightly` Foundry profile. |
| [`site.yml`](site.yml) | Mondays at 04:41 UTC, manual dispatch; only when the repository variable `PUBLISH_SITE` is `true` | Builds the static site from the approved reports in `reports/` and deploys it to GitHub Pages. Off until the repository opens. |

```mermaid
flowchart LR
    PR["Pull request"] --> CI["ci.yml"]
    CI --> CH["changes: repo standards + paths filter"]
    CH --> S["contracts / risk desk / local stack"]
    S --> ST["status"]
    CH --> ST
    TAG["v* tag"] --> REL["release.yml"]
    CRON["Weekly schedule"] --> NIGHT["contracts-nightly.yml"]
    CRON --> SITE["site.yml, when PUBLISH_SITE is true"]
```

## Keep Actions minutes low

The repository is private, so every job bills minutes, each rounded up to a whole minute.
Hold these rules when you change a workflow:

- **No `push` trigger.** Every change lands through a pull request, and its run already tested it.
- **Merge jobs that share a trigger and a setup.** A 5-second job still bills a full minute.
- **Path-filter every suite.** Only repo standards and `status` run on a docs-only change.
- **Schedule deep runs weekly**, and dispatch them by hand when a change needs them sooner.

Once the repository is public, standard GitHub-hosted runners are free and these limits can relax.

## Run CI locally

`make check` runs what CI runs for the paths you changed against `origin/main`.
`make check-all` forces every suite. A missing tool fails the gate.

## Before you push a tag

Pushing a `v*` tag needs the owner's approval (see the safety table in
[`AGENTS.md`](../../AGENTS.md)). No workflow deploys contracts to a public network.

## Removed workflows

The nightly E2E, testnet smoke, and service deploy workflows were removed when the project was cut down to its core: no cloud environment exists, and the services they exercised are gone
(the last four were replaced by the risk desk).
`contracts-deploy.yml` deployed the original vault to testnets and was removed with it.
