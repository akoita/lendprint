---
name: starting-work
description: |
  Begin an issue or feature: reconcile with parallel sessions, read the issue, branch from
  main, and write the failing test first. Use at the START of any task in this repo.
  Do NOT use when wrapping up — see finishing-work.
version: 1.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---

# Start Work

Creates a feature branch from the latest `main` and, when an issue number is provided, reads the issue and implements its content.

## Steps


1. **Fetch and checkout latest main**
```bash
git checkout main
git pull origin main
```

2. **If an issue number is provided**, fetch the issue details using the GitHub MCP tool:
   - Use `mcp_github-mcp-server_issue_read` with `method: "get"`, `owner: "akoita"`, `repo: "lendprint"`, and the issue number
   - Read the issue title, body, and labels

3. **Check roadmap fit** (AGENTS.md hard rule 11). Read
   [the roadmap](../../../docs/01_Foundation/ROADMAP.md) and the decision rule in
   [the strategy](../../../docs/01_Foundation/STRATEGY.md#deciding-whether-a-change-fits).
   Tell the user in one line which applies: an open milestone, repository health, or
   added value to the vision, and why. If none applies, stop and raise it with the
   owner as a proposal instead of building it.

4. **Derive the branch name** from the issue:
   - Extract the issue type from labels (e.g. `bug` → `fix/`, `enhancement` → `feat/`, `documentation` → `docs/`, default → `chore/`)
   - Slugify the issue title: lowercase, replace spaces with hyphens, remove special characters, truncate to 50 chars
   - Format: `<type>/<issue-number>-<slugified-title>`
   - Examples:
     - Issue #42 "Add WebSocket support" with label `enhancement` → `feat/42-add-websocket-support`
     - Issue #15 "Fix auth token expiry" with label `bug` → `fix/15-fix-auth-token-expiry`
     - Issue #89 "CI path-based filtering" (no label) → `chore/89-ci-path-based-filtering`

5. **If no issue number is provided**, ask the user for a branch name or description and derive the branch name from it using the same naming convention (`<type>/<description>`).

6. **Create and checkout the branch**
```bash
git checkout -b <branch-name>
```

7. **Confirm to the user** that the branch is created and report:
   - Branch name
   - Issue title and summary (if applicable)
   - Roadmap fit (step 3)
   - Ready to start implementation

8. **If an issue was provided, implement it**:
   - Use the Planning Mode workflow: research → plan → get approval → execute → verify
   - Follow all conventions from AGENTS.md (formatting, testing, logging, commit messages)
   - When implementation is complete, use the `finishing-work` skill to open the pull request

---

# Process Issue Workflow

When asked to process a GitHub issue, use this flow.

## 1. Fetch the issue details

```bash
gh issue view <ISSUE_NUMBER> --repo akoita/lendprint --json number,title,body,labels,state,url
```

## 2. Create and switch to an issue branch

Branch format: `issue-<NUMBER>-<short-kebab-description>`

```bash
git checkout main
git pull origin main
git checkout -b issue-<NUMBER>-<short-kebab-description>
```

## 3. Implement the change

- Re-read the issue scope and acceptance criteria.
- Update existing docs instead of creating duplicates where possible.
- Keep environment-dependent values in env/config files, not hardcoded in source.

## 4. Run validation

Run the relevant checks for the touched area:

```bash
make test
make test-contracts
```

Use narrower commands when the issue scope is smaller, but do not skip validation for the changed area.

## 5. Update documentation

- Update `README.md`, `docs/`, env examples, or `AGENTS.md` if behavior or architecture changed.
- If new guidance was introduced, keep the relevant skill in `.agents/skills/` in sync.

## 6. Prepare the branch for review

```bash
git status
git add <files>
git commit -m "fix: <concise summary>"
git push -u origin issue-<NUMBER>-<short-kebab-description>
```

Run `make pre-commit` if needed before pushing, or fix any hook changes and recommit.

## 7. Open a PR

```bash
gh pr create \
  --repo akoita/lendprint \
  --base main \
  --head issue-<NUMBER>-<short-kebab-description> \
  --title "<concise title> (#<ISSUE_NUMBER>)" \
  --body "<summary, validation, and Closes #<ISSUE_NUMBER>>"
```

## 8. Merge only with explicit approval

- Do not merge autonomously.
- After approval, prefer squash merge.
- After merge, realign local `main` and clean up the feature branch.
