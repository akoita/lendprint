# Documentation Standards

The policy for creating and updating docs in this repo. It applies to humans and agents
alike, and it binds this file too: if it grows past one screen, it has failed.

## The golden rule

**Before creating new documentation, check if an existing doc can be updated instead.**
Fewer, current files beat more, stale ones. Merge over multiply.

## Rules

1. **One source of truth per topic.** If two docs answer the same question, merge them and
   delete the loser. If a reader can't tell which of two docs to open, they overlap.
2. **No status-claim docs.** No `*_COMPLETE.md`, no `*_STATUS.md`. Status lives in the [feature catalogue](../features/README.md) and GitHub
   issues, and must be observable — not asserted (Hard Rule 1). An audit in June 2026 disproved
   eight such docs; they were deleted.
3. **No cloud/Terraform docs here.** They belong in the `fusion-prime-iac` repo (Hard Rule 6).
   Don't recreate `infra/` or its documentation in this repo.
4. **Procedures are skills; knowledge is docs.** A repeatable "how do I do X" belongs in
   [`.agents/skills/`](../../.agents/skills/) (loaded on demand). Design, rationale and state
   belong in `docs/`. Never restate a skill's body in a doc — link to it by name.
5. **Root-level `*.md` is an allowlist**: `README.md`, `AGENTS.md`, `CLAUDE.md` (imports
   `AGENTS.md`), `QUICKSTART.md`, `TESTING.md`, `SECURITY.md`, `CONTRIBUTING.md`. Anything
   else goes under `docs/`.
6. **Every doc lives in the taxonomy** — see [docs/README.md](../README.md):

   | Folder | Holds |
   |---|---|
   | `01_Foundation/` | vision, strategy, roadmap, original concept |
   | `02_Architecture/` | contract specs, security reviews, design analyses |
   | `features/` | the feature catalog: current state, one row and page per feature (path fixed by agent-toolkit's `docs_check.py`) |
   | `04_Operations/` | local development, release runbook |
   | `05_Processes/` | standards (this file), pre-commit, coding guidelines |

7. **Links must resolve.** Relative links only. A broken link is a bug.
8. **Never report invented metrics** (Hard Rule 3). Cite real output or write "not measured".
   The same applies to statuses, benchmarks and coverage numbers quoted in prose.
9. **Supersede by deleting.** Delete a doc once nothing current needs it, and point readers
   at its replacement in the same change. Git history keeps
   the old text; an in-tree archive only gets mistaken for current state.
10. **Add every new doc to [docs/README.md](../README.md).** A doc nobody can navigate to is a
    doc nobody maintains.
11. **No private strategy or decision docs.** They live in Linear, never in this repository
    (Hard Rule 10). Refer to them by title only.
12. **A user-visible change updates the feature catalog** ([features/README.md](../features/README.md))
    in the same pull request: the row's status and the feature's page.

## Doc lifecycle

- **Create** only after failing the golden rule — i.e. no existing doc fits. Place it in the
  taxonomy and index it in `docs/README.md`.
- **Update** it in the same change that invalidates it. A doc corrected "later" is a doc
  corrected never; stale docs are how AGENTS.md rotted for two months.
- **Delete** when superseded: remove it from `docs/README.md` and point readers at the
  replacement.

## Enforcement

Machine-checked by [`scripts/checks/check_docs_policy.py`](../../scripts/checks/check_docs_policy.py),
run by **pre-commit** (hook `check-docs-policy`) **and in CI** (`Repo Standards` job) — so it
cannot be bypassed with `--no-verify` (Hard Rule 4: green CI must mean tested).

It fails on:

| Check | Rule |
|---|---|
| A link or backticked repo path that doesn't resolve, in `AGENTS.md`, `.agents/**`, `docs/**` (living) or the root docs | 7 |
| A `file:///` machine-specific link | 7 |
| A reference to a retired path (`infra/terraform`, `infra/cloudbuild`, `scripts/cloudbuild`, `services/mock-gateway`) | 3 |
| A root-level `*.md` outside the allowlist | 5 |
| A `*_COMPLETE.md` / `*_STATUS.md` | 2 |

Rules 1, 4, 6, 8, 9, 10, 11 and 12 remain review-enforced: a machine can't tell whether
two docs overlap or whether a metric was invented.

The CI `Repo Standards` job adds [agent-toolkit](https://github.com/akoita/agent-toolkit)'s
`docs_check.py`, pinned to a release. It checks links in every Markdown file outside the
archives (service and contract READMEs included), the catalog's status values, and that
every page in `docs/features/` is listed. Prose follows the writing policy in
[AGENTS.md](../../AGENTS.md); the toolkit's `document-software` skill holds the full guide.

## Anti-patterns

- **Multiple quickstarts.** One `QUICKSTART.md`. New setup steps go into it, not beside it.
- **Per-environment duplicate docs.** One doc, parameterised by environment variables.
- **A "philosophy" doc split from the practice doc.** Rationale belongs next to the procedure
  it justifies; a standalone philosophy doc gets read once and rots.
- **READMEs that restate an existing doc.** Link to it instead.
- **Status reports as documentation.** → rule 2.
- **Sprint/agent working files committed as docs** (`task.md`, `walkthrough.md`,
  implementation plans). Merge anything durable into the permanent doc; the rest is scratch.
- **Governance prose nobody reads.** This file was 601 lines and violated its own concision
  rule. Keep it under ~120.

## See also

- [AGENTS.md](../../AGENTS.md) — hard rules and the skills table (paid on every interaction;
  keep it lean)
- [docs/README.md](../README.md) — the documentation index
