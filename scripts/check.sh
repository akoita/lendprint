#!/usr/bin/env bash
# The one-command quality gate: `make check`.
#
# Runs every check a pull request must pass, mirroring .github/workflows/ci.yml:
#   always        lint, docs policy, repo test guards, toolchain pins, guardrails, secret scan
#   when changed  contracts, the riskdesk package
#
# "Changed" means changed against the merge base with origin/main, the same
# selective model CI uses. `--all` (or `make check-all`) runs every suite.
#
# A missing tool for a suite that must run FAILS the gate with its install hint.
# Nothing is skipped silently (AGENTS.md hard rules 4 and 8).

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

ALL=0
BASE="${CHECK_BASE:-origin/main}"
for arg in "$@"; do
  case "$arg" in
    --all) ALL=1 ;;
    --base=*) BASE="${arg#--base=}" ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

FAILED=()
RAN=()
NOT_RUN=()

run() { # run <label> <command...>
  local label="$1"; shift
  printf '\n==> %s\n' "$label"
  if "$@"; then RAN+=("$label"); else FAILED+=("$label"); fi
}

need() { # need <tool> <install hint> -> 0 when present
  command -v "$1" >/dev/null 2>&1 && return 0
  printf '\n==> %s\nMISSING TOOL: %s. Install: %s\n' "$3" "$1" "$2"
  FAILED+=("$3 (missing $1)")
  return 1
}

changed_files() {
  local base
  base="$(git merge-base HEAD "$BASE" 2>/dev/null)" || return 1
  { git diff --name-only "$base"...HEAD; git diff --name-only HEAD; git ls-files --others --exclude-standard; } | sort -u
}

if [ "$ALL" -eq 0 ]; then
  if ! CHANGED="$(changed_files)"; then
    echo "Cannot find a merge base with $BASE (fetch it, or pass --base=<ref>); running every suite."
    ALL=1
  fi
fi
touched() { [ "$ALL" -eq 1 ] || grep -Eq "$1" <<<"${CHANGED:-}"; }

# ---------------------------------------------------------------- always ----
lint() { # tool versions from the root pyproject.toml + uv.lock, as in CI
  uv sync --locked -q &&
    uv run --locked --no-sync black --check src/riskdesk/ tests/ &&
    uv run --locked --no-sync isort --check-only src/riskdesk/ tests/ &&
    uv run --locked --no-sync ruff check src/riskdesk/ tests/
}
if need uv 'https://docs.astral.sh/uv/getting-started/installation/ (version in .tool-versions)' \
  "Lint & Format"; then
  run "Lint & Format" lint
fi

run "Docs Policy" python3 scripts/checks/check_docs_policy.py
run "Toolchain pins" python3 scripts/checks/check_toolchain_pins.py
run "No backup files" python3 scripts/checks/check_no_backup_files.py
run "Guardrails" python3 scripts/checks/check_guardrails.py
repo_tests() { # the root uv.lock's `test` group, as in CI (plus dev, so lint keeps its tools)
  uv sync --locked -q --group test &&
    uv run --locked --no-sync python -m pytest -c pytest.ini \
      tests/guards/ \
      -q -o addopts=''
}
if need uv 'https://docs.astral.sh/uv/getting-started/installation/ (version in .tool-versions)' \
  "Repo Test Guards"; then
  run "Repo Test Guards" repo_tests
fi

if need gitleaks 'https://github.com/gitleaks/gitleaks#installing' "Secret Scan"; then
  run "Secret Scan" gitleaks dir . --redact --no-banner
fi

# ---------------------------------------------------------- when changed ----
contracts() {
  (cd contracts/cross-chain && forge fmt --check && forge test) &&
    python3 scripts/checks/check_abi_export.py
}
if touched '^contracts/'; then
  if need forge 'foundryup --install v1.11.0 (https://getfoundry.sh)' "Smart Contracts"; then
    run "Smart Contracts" contracts
  fi
else
  NOT_RUN+=("Smart Contracts (contracts/ unchanged)")
fi

riskdesk() { # same as the CI Risk Desk and Security Scan jobs
  (cd sim && cargo fmt --check && cargo clippy --locked --release --all-targets -q -- -D warnings &&
    cargo test --locked --release -q && cargo build --locked --release -q) &&
    uv sync --locked -q &&
    uv run --locked --no-sync python -m pytest tests/unit tests/integration -q &&
    uv sync --locked -q --group security &&
    uv run --locked --no-sync mypy src/riskdesk/ &&
    uv run --locked --no-sync bandit -q -r src/riskdesk/ -ll
}
if touched '^(src|tests|sim)/|^(pyproject\.toml|uv\.lock|pytest\.ini|mypy\.ini)$'; then
  if need uv 'https://docs.astral.sh/uv/getting-started/installation/ (version in .tool-versions)' \
    "Risk Desk" && need anvil 'foundryup --install v1.11.0 (https://getfoundry.sh)' "Risk Desk" &&
    need cargo 'rustup toolchain install (version in .tool-versions)' "Risk Desk"; then
    run "Risk Desk" riskdesk
  fi
else
  NOT_RUN+=("Risk Desk (src/riskdesk/, tests/ unchanged)")
fi

# --------------------------------------------------------------- summary ----
printf '\n================ make check ================\n'
for item in "${RAN[@]:-}"; do [ -n "$item" ] && echo "PASS     $item"; done
for item in "${NOT_RUN[@]:-}"; do [ -n "$item" ] && echo "NOT RUN  $item"; done
for item in "${FAILED[@]:-}"; do [ -n "$item" ] && echo "FAIL     $item"; done
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "Gate FAILED. Fix the failures above before opening a pull request."
  exit 1
fi
[ "${#NOT_RUN[@]}" -eq 0 ] || echo "Suites marked NOT RUN had no changes; run 'make check-all' to force them."
echo "Gate passed."
