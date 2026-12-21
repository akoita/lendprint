#!/usr/bin/env python3
"""Enforce the documentation policy (docs/05_Processes/DOCUMENTATION_STANDARDS.md).

History this guard exists to prevent:
  - AGENTS.md rotted for two months, directing agents at Cloud Build,
    infra/cloudbuild and infra/terraform long after they were removed.
  - Eight *_COMPLETE.md / *_STATUS.md docs asserted completeness the June 2026
    audit disproved — Hard Rule 1 in document form.
  - ENVIRONMENTS.md documented GCP environments that do not exist; cloud docs
    belong to fusion-prime-iac, Hard Rule 6.

Checks (each maps to a numbered rule in the policy):
  1. links resolve            — rule 7  (agent docs + living docs + root docs)
  2. no retired paths         — rule 3  (cloud/infra exported to fusion-prime-iac)
  3. root *.md allowlist      — rule 5
  4. no status-claim docs     — rule 2  (*_COMPLETE.md / *_STATUS.md)

99_Archive/ was deleted; the exemption stays so a
restored archive is not linted.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ARCHIVE = "99_Archive"

# Only validate backticked paths anchored at a real top-level directory. Anything
# else in a doc is legitimately not a repo path: branch names (feat/42-x), GitHub
# repo refs (akoita/fusion-prime-iac), or paths relative to a service dir.
TOP_LEVEL = (
    "services/",
    "src/riskdesk/",
    "contracts/",
    "docs/",
    "tests/",
    "reports/",
    "frontend/",
    "scripts/",
    ".agents/",
    ".github/",
)
# Text between agent-toolkit managed markers is installed by the toolkit and
# names files in the toolkit, not in this repository (for example the writing
# policy's `scripts/install_policy.py`). Its paths are not ours to validate.
MANAGED_BLOCK = re.compile(
    r"<!-- agent-toolkit:([a-z-]+) -->.*?<!-- /agent-toolkit:\1 -->", re.DOTALL
)
LINK = re.compile(r"\[[^\]]+\]\((?!https?://|#|mailto:)([^)#]+)")
CODEPATH = re.compile(r"`([a-zA-Z0-9_./-]+/[a-zA-Z0-9_./-]+)`")

# Retired paths that must never reappear (each was removed/exported deliberately).
FORBIDDEN = {
    "infra/cloudbuild": "Cloud Build was retired; CI is GitHub Actions (archived in fusion-prime-iac)",
    "infra/terraform": "exported to the fusion-prime-iac repo",
    "scripts/cloudbuild": "exported to fusion-prime-iac (legacy/cloudbuild)",
    "services/mock-gateway": "removed with the old services",
}

# Rule 5 — root-level *.md allowlist. Permitted if present; none are required.
ROOT_ALLOWLIST = {
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",  # imports AGENTS.md with `@AGENTS.md`
    "QUICKSTART.md",
    "TESTING.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
}

# Rule 2 — status-claim docs. Status must be observable, not asserted.
BANNED_SUFFIXES = ("_COMPLETE.md", "_STATUS.md")


def is_archived(path: Path) -> bool:
    return ARCHIVE in path.parts


# The policy doc must be able to NAME the retired paths in order to ban them.
FORBIDDEN_EXEMPT = {"docs/05_Processes/DOCUMENTATION_STANDARDS.md"}


def agent_docs() -> list[Path]:
    """Docs that direct an agent to act — every path in them must be real."""
    targets = [REPO / "AGENTS.md", *sorted((REPO / ".agents").rglob("*.md"))]
    return [t for t in targets if t.exists()]


def doc_targets() -> list[Path]:
    """AGENTS.md + agent skills + every living doc + the allowlisted root docs."""
    targets = agent_docs()
    targets += sorted(p for p in (REPO / "docs").rglob("*.md") if not is_archived(p))
    targets += [REPO / n for n in ("README.md", "QUICKSTART.md", "TESTING.md")]
    return [t for t in targets if t.exists()]


def check_doc(path: Path, *, strict_paths: bool) -> list[str]:
    """strict_paths: also validate backticked repo paths.

    Only agent docs get strict_paths. Design and analysis docs legitimately
    describe *proposed* files that do not exist yet (e.g. a service sketched in
    an architecture doc); flagging those would punish design work. A broken
    markdown LINK, by contrast, is always a bug — so links are checked everywhere.
    """
    text = MANAGED_BLOCK.sub("", path.read_text())
    rel = path.relative_to(REPO)
    problems: list[str] = []

    if str(rel) not in FORBIDDEN_EXEMPT:
        for bad, why in FORBIDDEN.items():
            if bad in text:
                problems.append(f"{rel}: references retired path '{bad}' — {why} [rule 3]")

    for href in LINK.findall(text):
        href = href.strip().rstrip("/")
        if not href or "*" in href or " " in href:
            continue
        # Machine-specific links must never be committed. An absolute path may
        # resolve on the author's machine and nowhere else — CI caught three of
        # these that a local run could not see. Checked on link TARGETS,
        # not raw text: the policy doc names this rule in prose.
        if href.startswith("file://"):
            problems.append(f"{rel}: machine-specific file:// link: {href} [rule 7]")
            continue
        if href.startswith("/"):
            problems.append(f"{rel}: absolute path link (machine-specific): {href} [rule 7]")
            continue
        if not (path.parent / href).resolve().exists():
            problems.append(f"{rel}: broken link: {href} [rule 7]")

    if strict_paths:
        for cand in CODEPATH.findall(text):
            cand = cand.strip().rstrip("/")
            if not cand or "*" in cand or " " in cand or cand.startswith(("http", "@")):
                continue
            if not cand.startswith(TOP_LEVEL):
                continue  # branch name, repo ref, or service-relative path — not ours
            if not (REPO / cand).exists():
                problems.append(f"{rel}: path does not exist: {cand} [rule 7]")
    return problems


def check_structure() -> list[str]:
    problems: list[str] = []

    for md in sorted(REPO.glob("*.md")):
        if md.name not in ROOT_ALLOWLIST:
            problems.append(
                f"{md.name}: root-level docs are an allowlist — move it under docs/ "
                f"or extend ROOT_ALLOWLIST deliberately [rule 5]"
            )

    for md in sorted(REPO.glob("docs/**/*.md")):
        if is_archived(md):
            continue  # archived status reports are the whole point of the archive
        if md.name.endswith(BANNED_SUFFIXES):
            problems.append(
                f"{md.relative_to(REPO)}: status-claim docs are banned; status belongs in the "
                f"audit doc + GitHub issues and must be observable [rule 2, Hard Rule 1]"
            )
    return problems


def main() -> int:
    targets = doc_targets()
    strict = set(agent_docs())
    problems = [p for t in targets for p in check_doc(t, strict_paths=t in strict)]
    problems += check_structure()

    if problems:
        print(
            "Docs policy violations (docs/05_Processes/DOCUMENTATION_STANDARDS.md):\n",
            file=sys.stderr,
        )
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print(f"\n{len(problems)} violation(s).", file=sys.stderr)
        return 1

    print(f"docs policy OK ({len(targets)} docs checked)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
