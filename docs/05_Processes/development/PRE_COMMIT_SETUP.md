# Pre-commit Hooks Setup

For a contributor setting up a machine: install the hooks that run on every
`git commit`. `make check` remains the pre-PR gate; the hooks only catch the
cheap problems earlier.

## Install

Prerequisite: [uv](https://docs.astral.sh/uv/getting-started/installation/), at
the version in `.tool-versions`. pre-commit itself is locked in the root
`uv.lock` (dev group), so nothing is installed with pip.

```bash
make setup-pre-commit      # uv sync, pre-commit install, first run on all files
```

Expected result: `Pre-commit hooks installed.` The first run downloads each
hook's environment and may reformat files; review and commit those changes.

## Run and update

```bash
make pre-commit            # every hook on every file
make pre-commit-update     # bump hook revisions in .pre-commit-config.yaml
uv run pre-commit run black --all-files   # one hook
```

## What the hooks check

The source of truth is `.pre-commit-config.yaml`. Today it runs:

| Hook | Checks | CI equivalent |
|---|---|---|
| `black`, `isort` | Python formatting and import order | Lint & Format job |
| `foundry-fmt` | Solidity formatting, when `forge` is installed | `forge fmt --check` in the contracts job |
| `check-docs-policy` | Agent and docs links resolve, root allowlist | Repo Standards job |
| `gitleaks` | Secrets in staged changes | Secret scan in Repo Standards |
| `pre-commit-hooks` | YAML, JSON, TOML, merge markers, private keys, large files, line endings | none |

Ruff, Bandit and mypy are not hooks. They run in CI and, for ruff, in
`make check`.

## When it fails

- **The first commit aborts after reformatting.** The hook changed files.
  Stage them and commit again, then check `git log` (AGENTS.md hard rule 7).
- **`uv: command not found`.** Install uv at the pinned version and rerun
  `make setup-pre-commit`.
- **`foundry-fmt` prints "Foundry not available".** The hook skips without
  `forge`; install Foundry at the version in `.tool-versions`.
