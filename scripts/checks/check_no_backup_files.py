#!/usr/bin/env python3
"""Fail when a backup or disabled file is tracked.

Files ending in .bak, .backup or .disabled are copies nobody runs. Delete them;
git history keeps the old version. Vendored trees (lib/, node_modules/) are
ignored. Uses only the standard library and `git ls-files`.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SUFFIXES = (".bak", ".backup", ".disabled")
VENDORED = ("lib/", "node_modules/")


def offenders(paths: list[str]) -> list[str]:
    return [
        p
        for p in paths
        if p.endswith(SUFFIXES)
        and not any(part in f"/{p}" for part in (f"/{v}" for v in VENDORED))
    ]


def main() -> int:
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    bad = offenders(tracked)
    if bad:
        print("Backup or disabled files are tracked; delete them (git history keeps them):")
        for p in bad:
            print(f"  - {p}")
        return 1
    print(f"No backup files ({len(tracked)} tracked files checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
