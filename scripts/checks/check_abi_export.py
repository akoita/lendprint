#!/usr/bin/env python3
"""Fail when a committed ABI in `contracts/abi/` differs from the contract as built.

`contracts/abi/<Name>.json` is the ABI other programs read. It is exported by hand after
a contract change, so it can fall behind the source. Run after `forge build`:

  python3 scripts/checks/check_abi_export.py

To export again: `jq '.abi' contracts/out/<Name>.sol/<Name>.json > contracts/abi/<Name>.json`.

Uses only the standard library.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXPORTED = REPO / "contracts" / "abi"
BUILT = REPO / "contracts" / "out"


def main() -> int:
    problems = []
    exported = sorted(EXPORTED.glob("*.json"))
    if not exported:
        problems.append(f"no ABI in {EXPORTED.relative_to(REPO)}")
    for path in exported:
        artifact = BUILT / f"{path.stem}.sol" / path.name
        if not artifact.exists():
            problems.append(f"{path.name}: no build artifact; run `forge build` first")
        elif json.loads(artifact.read_text())["abi"] != json.loads(path.read_text()):
            problems.append(
                f"{path.name}: differs from the build; export it again with "
                f"`jq '.abi' {artifact.relative_to(REPO)} > {path.relative_to(REPO)}`"
            )
    for problem in problems:
        print(f"ABI export: {problem}", file=sys.stderr)
    if not problems:
        print(f"ABI export agrees with the build: {', '.join(p.name for p in exported)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
