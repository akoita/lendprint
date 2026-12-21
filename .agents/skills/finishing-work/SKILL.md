---
name: finishing-work
description: |
  Wrap up a branch: verify against the acceptance criteria for real, run the affected suites,
  open the PR with evidence, wait for green CI, squash-merge. Use when finishing, closing out,
  or preparing a PR. Do NOT use when starting — see starting-work.
version: 1.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---

# Finish Issue Workflow

Use this workflow when the user asks to finish, wrap up, close out, or finalize work on the current branch.

> No-issue mode: if the work is not tied to a GitHub issue, skip issue-specific naming and `Closes #N` references.

## 1. Verify branch and status

```bash
git branch --show-current
git status
```

- If you are on `main`, switch to the relevant feature branch first.
- For issue work, the preferred branch format is `issue-<NUMBER>-<short-kebab-description>`.

## 2. Re-check implementation coverage

- If an issue exists, fetch it again and compare the acceptance criteria to the actual code and docs:

```bash
gh issue view <ISSUE_NUMBER> --repo akoita/lendprint --json number,title,body,labels,state,url
```

- Confirm every changed file contributes to the intended scope.

## 3. Check tests for changed areas

```bash
git diff --name-only main...HEAD
```

- Add or update tests for changed risk desk code, contracts, or scripts where appropriate.
- Follow the repo testing policy in `AGENTS.md`: prefer real infrastructure for integration coverage and document any remaining mocks with `# MOCK: <reason>`.

## 4. Run validation

Run the gate first. It runs what CI runs: lint, docs policy, repo guards, toolchain pins and
the secret scan, plus the contract and risk desk suites for whatever changed.

```bash
make check          # make check-all forces every suite
```

Then run anything the gate does not cover for your change, for example:

```bash
make test-e2e-local                              # the escrow pipeline, hermetic
```

- Do not proceed while the gate or the relevant checks are failing.
- A user-visible change updates its row and page in `docs/features/`.

## 5. Update docs and architecture notes

- Update existing docs in place rather than creating duplicates.
- Update env templates for any new configuration.
- Update `AGENTS.md` if repo-wide guidance changed.
- Update the `finishing-work` skill if the process itself changed.

## 6. Security and config review

Before committing:

- Check for hardcoded secrets, RPC endpoints, contract addresses, or credentials.
- Make sure no `.env`, secret exports, deployment artifacts, or other ignored runtime files are being committed.
- Confirm new environment variables are documented in example env files.

## 7. Commit and push

```bash
git add <files>
git commit -m "fix: <concise summary>"
git push -u origin <branch-name>
```

Run `make pre-commit` when appropriate, or fix hook changes and recommit.

## 8. Create the PR

```bash
gh pr create \
  --repo akoita/lendprint \
  --base main \
  --head <branch-name> \
  --title "<concise title>" \
  --body "<summary, validation, and Closes #<ISSUE_NUMBER> if applicable>"
```

## 9. Merge only with approval

- Never merge before explicit user approval.
- Prefer squash merge.
- After merge, clean up:

```bash
git checkout main
git pull origin main
git branch -D <branch-name> 2>/dev/null || true
```

---

# Create Pull Request

Follow this workflow when preparing changes for merge into `main`.

## 1. Create a branch

Branch naming: `<type>/<description>`

Types: `feat/`, `fix/`, `docs/`, `chore/`, `refactor/`, `test/`

```bash
git checkout main && git pull origin main
git checkout -b <type>/<description>
```

## 2. Make changes

Follow the domain-specific conventions:
- **Python (`src/riskdesk/`, `tests/`)**: run `make fmt`
- **Solidity**: run `forge fmt`

## 3. Run pre-commit checks

// turbo
```bash
make pre-commit
```

If auto-fixes were applied, re-stage the files:

```bash
git add -u
```

## 4. Commit with Conventional Commits

```bash
git commit -m "<type>(<scope>): <description>"
```

Examples:
- `feat(settlement): add batch processing endpoint`
- `fix(auth): handle token expiry in AuthContext`
- `docs(readme): update quickstart commands`
- `test(contracts): add fuzz tests for SharesMath`

## 5. Run relevant tests

// turbo
```bash
# For contract changes:
cd contracts/cross-chain && forge test -vvv

# For risk desk changes:
uv sync --locked && uv run pytest

```

## 6. Push and create PR

```bash
git push origin <branch-name>
```

Then create the PR via GitHub CLI or the web UI. Target `main` as the base branch.

**PR template checklist** (`.github/pull_request_template.md` asks for a summary, verification
with real output, documentation and risk):
- [ ] `make check` passes
- [ ] Pre-commit hooks pass
- [ ] Tests pass for affected domain
- [ ] No hardcoded success payloads or fake-user fallbacks
- [ ] Documentation updated if behavior changed
- [ ] No committed artifacts (broadcast/, *.tfplan, .anvil-state*)

## 7. After merge

```bash
git checkout main && git pull origin main
git branch -d <branch-name>
```

## Critical reminders

- `main` is protected — direct pushes are rejected
- **Squash merge** is preferred for feature branches
- Never suppress test failures with `|| true` in CI
