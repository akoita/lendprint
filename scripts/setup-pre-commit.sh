#!/bin/bash
# Install Lendprint's pre-commit hooks (.pre-commit-config.yaml).
# pre-commit is locked in the root uv project's dev group.
set -euo pipefail

if ! command -v uv &>/dev/null; then
  echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/ (version in .tool-versions)" >&2
  exit 1
fi

uv sync --locked
uv run --locked --no-sync pre-commit install

# The first run downloads every hook environment and may reformat files.
uv run --locked --no-sync pre-commit run --all-files || {
  echo "Some hooks failed or reformatted files. Review the changes and run 'make pre-commit' again."
}
echo "Pre-commit hooks installed."
