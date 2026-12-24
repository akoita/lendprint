# Lendprint — AI Agent Coding Standards

> Single source of truth for every coding agent (Claude Code · Codex · Gemini).
> `CLAUDE.md` imports this file with `@AGENTS.md` — edit only `AGENTS.md`.
> This file is paid on every interaction. Keep it lean; push detail into `.agents/skills/`,
> and `docs/`.

## What this repo is
A **personal training project**, not a commercial product: a web3/DeFi reference
implementation. The isolated lending market in
`contracts/cross-chain/src/lending/` (share accounting, oracle checks, liquidation, explicit
bad debt) is the headliner; `src/riskdesk/`, a Python risk desk that watches it, is the off-chain
half. Optimise for demonstrable engineering judgment, not feature count.

- Direction: [vision](docs/01_Foundation/VISION.md), [strategy](docs/01_Foundation/STRATEGY.md),
  [roadmap](docs/01_Foundation/ROADMAP.md) (hard rule 11)
- What the repository is, how to run it → [README.md](README.md)
- What exists today, feature by feature → [docs/features/README.md](docs/features/README.md)
- Honest status (what works / what's partial) → the status column in [docs/features/README.md](docs/features/README.md) and each feature page's Limits
- Cloud infra + ADRs → [`akoita/fusion-prime-iac`](https://github.com/akoita/fusion-prime-iac) (separate repo)

## Architecture boundaries
Each top-level directory owns one concern. Dependencies flow **downwards** in this table:
contracts know nothing off-chain; the risk desk reads the chain, never the reverse.

| Path | Owns | May depend on |
|---|---|---|
| `contracts/` | Solidity + **Foundry**, one project in `cross-chain/`: the lending market in `src/lending/`, a CCIP example in `src/examples/`. Canonical ABIs in `contracts/abi/` | nothing in this repo |
| `src/riskdesk/` | Python risk desk, one package and CLI. Hexagonal: `domain/` pure stdlib + ports (a test enforces it), `adapters/` (JSON-RPC, SQLite, notifiers), `app/` wiring | contract ABIs and on-chain reads only |
| `sim/` | `lendprint-sim`, the Rust fork engine on revm that the stress runner can drive instead of Anvil. Reads only through the local relay | nothing in this repo |
| `reports/` | Market reports as JSON: drafts and the approved ones the site publishes | written by `riskdesk report`, approved by a person |
| `tests/` | Risk desk tests (`unit/`, `integration/` on Anvil) and repo guards (`guards/`) ([testing strategy](docs/05_Processes/testing/README.md)) | everything, read-only |
| `docs/`, `.agents/` | Knowledge, and agent skills (procedures) | — |

Cloud infrastructure is **not** in this repo → `fusion-prime-iac` (hard rule 6).

## Commands and quality gates
Toolchain: Python 3.13, uv, Foundry 1.11.0 and Rust (for `sim/`), pinned in
`.tool-versions`; solc 0.8.30 (`contracts/cross-chain/foundry.toml`).

**`make check` is the gate.** Run it before every pull request. It runs what CI runs: lint,
docs policy, repo test guards, toolchain pins, guardrails and the secret scan always, plus
the contract and risk desk suites for whatever changed against `origin/main`.
`make check-all` forces every suite. A missing tool fails the gate; nothing is skipped silently.

```bash
make check                 # the pre-PR gate   make check-all        # every suite
make local-full            # local stack
cd contracts/cross-chain && forge test          # contract suite
uv sync --locked && uv run pytest              # risk desk (integration needs anvil, forge)
uv run riskdesk --help                          # the risk desk CLI
uv run black src/riskdesk/ tests/ && uv run isort src/riskdesk/ tests/ && uv run ruff check src/riskdesk/ tests/
```

CI is **GitHub Actions** (`.github/workflows/ci.yml`): selective per changed module, with the
`Repo Standards` job (secrets, toolchain pins, docs check, baseline audit) on every run.

## Hard rules (never violate — each earned by a real incident)
1. **Never claim ✅ COMPLETE for sandbox/mock behaviour.** Fiat was documented "Complete"
   while running Circle sandbox + Stripe test keys. Status must be observable
   (`/health` exposes `payment_mode`).
2. **No silent partial features.** Stubs self-flag (`# STUB:` / `# MOCK: <reason>`). The audit's
   central finding was mock/placeholder behaviour presented as working.
3. **Never report invented metrics.** Cite real output or say "not measured".
4. **Green CI must mean tested.** No silent marker exclusions, no auto-passing gates. CI here
   validated *nothing* for months and a `not integration` marker hid the largest service's
   tests.
5. **No standing cloud infrastructure.** Cost is the binding constraint; environments are
   ephemeral (apply → smoke → destroy). No cloud environment currently exists — never assume a
   deployed service is reachable. The one planned exception is the serverless history
   warehouse in the [strategy](docs/01_Foundation/STRATEGY.md): no compute, pay per query,
   hard budget cap, created through `fusion-prime-iac`. → ADR-001 in `fusion-prime-iac`.
6. **Repo boundary:** application code, contracts, app CI, Dockerfiles, local stack here.
   All Terraform/cloud delivery in `fusion-prime-iac`. Don't recreate `infra/` here.
7. **Branch + PR only, never commit to `main`.** `<type>/<id>-<kebab>`; AI commits carry a
   `Co-Authored-By` trailer. (The pre-commit hook reformats and aborts the first commit —
   always re-check `git log` afterwards.)
8. **Tests are the contract.** Real at the boundary under test, pure inside; concrete stubs
   over `AsyncMock`; no bare `time.sleep` (guarded by `tests/guards/`); a test builds the
   world it needs and never targets a deployed environment; live tests gated behind
   `E2E_LIVE=1` and skipping loudly. → `.agents/skills/writing-tests`
9. **Reconcile before you start.** Multiple agents/sessions work this repo in parallel:
   `git pull` and check recent PRs before touching anything.
10. **Private strategy stays out of the repo** (owner directive, 2026-11). Treat this
    repository as public: it is meant to be read by anyone. Private
    decisions and strategy documents (business direction, pricing, positioning rethinks,
    go/no-go calls) are written to Linear, never committed here or to any public repo. Refer
    to them by title only; never paste their content into code, docs, issues or PRs.
11. **Every change fits the direction.** Before starting, check it against the
    [vision](docs/01_Foundation/VISION.md), [strategy](docs/01_Foundation/STRATEGY.md) and
    [roadmap](docs/01_Foundation/ROADMAP.md): it serves an open milestone or repository health,
    or it adds clear value to the vision. Say which in the PR's "Roadmap fit" section. If
    neither, don't build it; raise it with the owner. Trending is not value (owner directive,
    2026-12).

## Change delivery
`reconcile → check roadmap fit → branch → failing test → implement → verify for real → PR with evidence → CI green → squash-merge`

- One branch and one pull request per change, from `main`. Fill in the PR template: summary,
  roadmap fit, verification with real output, documentation, risk.
- `make check` passes locally before the PR opens; CI must be green before merge.
- A user-visible change updates its row and page in `docs/features/` in the same PR.
- **Only the owner approves a merge.** Squash-merge, then delete the branch.
- Releases follow [the release runbook](docs/04_Operations/operations/RELEASING.md).

## Data and safety rules
Stop and get the owner's explicit approval before any of these:

| Side effect | Why |
|---|---|
| Merging a pull request, pushing a tag, running a release or deploy workflow | Hard to undo; a `v*` tag also triggers `release.yml` |
| Broadcasting a transaction to a public testnet | Spends the owner's gas and keys; mainnet is out of scope until an external audit |
| Creating any cloud resource | Hard rule 5 |
| Rewriting git history or force-pushing | Other sessions work in parallel (hard rule 9) |

What may leave the machine:

- **Never secrets.** No keys, tokens or `.env` contents in commits, issues, PRs, logs or
  prompts. `gitleaks` blocks them in pre-commit and CI; its allowlist is `.gitleaks.toml`.
  Anvil's default keys are public by design and allowlisted.
- **Never private strategy** (hard rule 10).
- Security scan output contains source and exploit steps: write it outside the working tree
  and never attach it to a pull request.

## When you are changing X, read Y
Detailed procedures are **skills**, loaded on demand: the model picks one when the task
matches its description, and you can invoke it by name. Project skills live in
`.agents/skills/` (symlinked as `.claude/skills`, [Agent Skills](https://agentskills.io)
format). Toolkit skills come from the [`agent-toolkit`](https://github.com/akoita/agent-toolkit)
plugins enabled in `.claude/settings.json`, pinned there to a reviewed commit (`ref`).

| When you are… | Read |
|---|---|
| Starting an issue | `starting-work` |
| Finishing: verify, PR with evidence | `finishing-work` |
| Writing or fixing Python tests | `writing-tests` |
| Changing a contract or its tests | `contract-testing`, then `contract-security-review` before the PR |
| Adding a contract | `adding-a-contract` |
| Running the local stack | `running-local-stack` |
| Deploying contracts (Anvil, testnet) | `deploying-contracts` |
| Defining a sprint | `creating-a-sprint`; toolkit `plan-milestone` for the dependency graph and closing a milestone |
| Writing or restructuring docs, or the feature catalog | toolkit `document-software` + [the docs policy](docs/05_Processes/DOCUMENTATION_STANDARDS.md) |
| Auditing security: repo, diff, scanners, CI and dependencies, threat model, contracts | toolkit `security-audit`, `security-review`, `security-scan`, `security-supply-chain`, `security-threat-model`, `security-smart-contracts` |
| Checking this repo against the shared practices | toolkit `project-baseline`; decisions live in `.agent-toolkit/baseline.json` |
| Orchestrating a large multi-part change | toolkit `maestro` |

## Context map
| Type | Where |
|---|---|
| Instructions | this file (always loaded) |
| Knowledge | `docs/` — positioning, feature catalog, audit, architecture; ADRs in `fusion-prime-iac` |
| Memory / status | `docs/features/` (status per feature), GitHub issues |
| Private decisions / strategy | Linear (private) — never in this repo (Hard rule 10) |
| Examples | `contracts/cross-chain/test/`, `tests/unit/`, `tests/integration/` |
| Tools | `.agents/skills/`, `Makefile`, toolkit plugins |

<!-- agent-toolkit:writing-policy -->

## Writing documentation

Write each document for one named reader and one task. Hold it to three tests:

- **Useful:** lead with the answer, result or command. Every section helps the
  reader decide, do or verify something. Cut history, narration and what the
  code already says.
- **Concise:** one point per paragraph, at most four sentences, sentences under
  about 25 words, plain words. Use a list or table for parallel items, and
  restructure prose blocks longer than about 120 words. Source line wrapping is
  not paragraph structure.
- **Complete:** give what the reader needs to finish without asking:
  prerequisites, copy-paste-safe commands, the expected result, and what to do
  when it fails. Link to the canonical source instead of copying it.

Describe the system by concept, not as a changelog, and draw a Mermaid diagram
for each flow, state machine or component map. Split a section past about 150
lines and a page past about 4,000 words. State what is true now, label
proposals and plans, and delete stale content in the same change. When the
tests pull apart, completeness wins in procedures and concision wins in
overviews.

The full guide is the agent-toolkit `document-software` skill
(`references/writing.md`). This section is installed by its
`scripts/install_policy.py`; edit the skill, not this copy.

<!-- /agent-toolkit:writing-policy -->
