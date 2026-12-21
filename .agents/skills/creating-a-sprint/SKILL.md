---
name: creating-a-sprint
description: |
  Define and launch a sprint: pick the most interesting goal from the prioritized
  backlog, select a small mix of issues (feature, bugfix, docs/security,
  strategy/product, iac), create the GitHub milestone, and set the working order.
  Use when the user asks for a new/next sprint, or when the current sprint's
  milestone is exhausted and work should continue.
  Do NOT use for executing the selected issues — see starting-work / finishing-work.
version: 1.0.0
allowed-tools: Bash Read Grep
metadata:
  author: akoita
---

# Creating a Sprint

A sprint = a **GitHub milestone** holding a deliberate selection of open issues.
Sprints are how this repo paces work (owner's definition, 2026-07): not a fixed
cadence, not oldest-first — **a selection of issues privileging the most
interesting goal at the moment**, deliberately mixing kinds of work.

## Selection principles

1. **One headline goal names the sprint.** Pick it from the prioritized backlog
   (P1 first), from the next open milestone in
   [the roadmap](../../../docs/01_Foundation/ROADMAP.md) (hard rule 11). Strategy
   documents are private and live in Linear (hard rule 10); refer to them by
   title only. "Most
   interesting" = highest learning + reviewer-visible value *now*, not
   backlog age.
2. **Mix kinds deliberately.** A sprint is not feature-only. Typical shape,
   3–6 issues total:
   - 1–2 **feature** issues forming the headline goal
   - 1 small **bug fix** (something annoying and bounded, e.g. a CI defect)
   - 1 **docs / security / strategy** item (ADR, threat model, positioning) —
     these double as filler while waiting on CI or reviews
   - **iac work** when the goal needs an environment (lives in
     `fusion-prime-iac`; this repo only references it)
   - optionally 1 **stretch** item, explicitly labeled as such
3. **Owner gates stay small and batched.** Anything needing the owner (keys,
   funds, console clicks, ADR accept) is listed in the milestone description
   up front, each ≤15 min. Never mid-sprint surprises.
4. **Respect the cost posture.** No standing cloud infrastructure (ADR-001 in
   fusion-prime-iac). Local + testnet only unless the owner explicitly funds
   an environment.

## Procedure

1. **Reconcile first** (Hard Rule 9): `git pull`, check open PRs and recent
   merges — another session may have moved the board.
2. **Check the previous sprint**: list milestones, close it out if exhausted
   (see "Closing a sprint").
   ```bash
   gh api repos/akoita/lendprint/milestones --jq '.[] | "\(.number) \(.title) open:\(.open_issues) closed:\(.closed_issues)"'
   ```
3. **Survey the backlog** and pick the headline + mix:
   ```bash
   gh issue list --repo akoita/lendprint --state open --limit 50 \
     --json number,title,labels -q '.[] | "#\(.number)\t[\([.labels[].name] | join(","))]\t\(.title)"'
   ```
4. **Create the milestone** — number sprints sequentially; title carries the goal:
   ```bash
   gh api repos/akoita/lendprint/milestones \
     -f title="Sprint <N> — <headline goal>" \
     -f description="Goal: <one sentence>. Mix: feature (#A, #B), bugfix (#C), docs/security (#D), stretch (#E). Owner gates: <list or 'none'>." \
     --jq '.number'
   ```
5. **Assign the issues**:
   ```bash
   gh api -X PATCH repos/akoita/lendprint/issues/<issue> -F milestone=<milestone-number>
   ```
6. **Announce the working order** to the user: headline first (via
   `starting-work`), filler items slotted into CI/review wait time.

## Closing a sprint

- Every issue in the milestone is closed (with evidence) or explicitly moved
  to the next sprint / back to the backlog with a comment saying why.
- Close the milestone: `gh api -X PATCH repos/akoita/lendprint/milestones/<n> -f state=closed`
- Post a short retro on the milestone-closing PR or the headline issue:
  what shipped, what moved, what was learned (honest — no "✅ complete" for
  partial work, Hard Rule 1).
- Update `docs/features/` status docs only if project state materially
  changed; live tracking stays in GitHub issues.

## Anti-patterns

- A sprint that is 100% one kind of work (pure feature or pure refactor).
- Adding issues mid-sprint without removing something of equal size.
- A milestone with no headline — if the sprint's goal can't be named in the
  title, the selection is wrong.
- Carrying an issue silently across 2+ sprints — demote it to the backlog
  with a comment instead.
