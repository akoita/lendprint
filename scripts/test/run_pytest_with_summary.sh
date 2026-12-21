#!/usr/bin/env bash

set -o pipefail

if [[ $# -lt 2 ]]; then
  echo "Usage: $0 <label> <pytest command...>" >&2
  exit 2
fi

label="$1"
shift

log_file="$(mktemp)"
trap 'rm -f "${log_file}"' EXIT

"$@" 2>&1 | tee "${log_file}"
pytest_status=${PIPESTATUS[0]}

summary_line="$(
  grep -E '([0-9]+ (passed|failed|errors?|skipped|deselected|xfailed|xpassed)|no tests collected).* in [0-9.]+s|={2,} .* (passed|failed|errors?|skipped|deselected|xfailed|xpassed).* ={2,}' "${log_file}" \
    | tail -1 \
    | sed -E 's/^=+ //; s/ =+$//'
)"
if [[ -z "${summary_line}" ]]; then
  summary_line="no pytest terminal summary found"
fi

skipped_count="$(
  SUMMARY_LINE="${summary_line}" python - <<'PY'
import os
import re

summary = os.environ["SUMMARY_LINE"]
match = re.search(r"(\d+) skipped", summary)
print(match.group(1) if match else "0")
PY
)"

echo "Pytest skip summary: ${label}: ${skipped_count} skipped (${summary_line})"

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    echo "### Pytest Summary"
    echo ""
    echo "| Suite | Skipped | Terminal summary |"
    echo "|---|---:|---|"
    echo "| ${label} | ${skipped_count} | ${summary_line} |"
  } >> "${GITHUB_STEP_SUMMARY}"
fi

summary_file="${PYTEST_SKIP_SUMMARY_FILE:-}"
if [[ -z "${summary_file}" && -d /workspace ]]; then
  summary_file="/workspace/pytest-skip-summary.tsv"
fi

if [[ -n "${summary_file}" ]]; then
  mkdir -p "$(dirname "${summary_file}")"
  printf '%s\t%s\t%s\n' "${label}" "${skipped_count}" "${summary_line}" >> "${summary_file}"
fi

if [[ "${pytest_status}" -eq 5 && "${PYTEST_ALLOW_NO_TESTS:-0}" == "1" ]]; then
  echo "Pytest collected no runnable tests for ${label}; treating as success because PYTEST_ALLOW_NO_TESTS=1"
  exit 0
fi

exit "${pytest_status}"
