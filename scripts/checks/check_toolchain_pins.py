#!/usr/bin/env python3
"""Keep the pinned toolchain versions in agreement.

`.tool-versions` is the pin developers and agents read (mise, asdf). CI and the
Dockerfile pin the same runtimes in their own files; this guard fails when they
disagree, so a version bump has to touch every place in one change.

  python  .tool-versions  ==  PYTHON_VERSION in every workflow that sets it
  foundry .tool-versions  ==  FOUNDRY_VERSION in every workflow that sets it,
                              and scripts/ci/install_foundry.sh pins its SHA-256
  uv      .tool-versions  ==  UV_VERSION in every workflow that sets it, and the uv image tag in
                              src/riskdesk/Dockerfile
  rust    .tool-versions  ==  RUST_VERSION in ci.yml (the fork simulator in sim/)

Uses only the standard library.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def tool_versions() -> dict[str, str]:
    pins = {}
    for line in (REPO / ".tool-versions").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, version = line.split(None, 1)
            pins[name] = version.strip()
    return pins


def main() -> int:
    pins = tool_versions()
    problems = []

    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    match = re.search(r"^\s*PYTHON_VERSION:\s*['\"]?([0-9.]+)", ci, re.MULTILINE)
    ci_python = match.group(1) if match else None
    if pins.get("python") != ci_python:
        problems.append(
            f"python: .tool-versions has {pins.get('python')!r}, "
            f"ci.yml PYTHON_VERSION has {ci_python!r}"
        )

    match = re.search(r"^\s*RUST_VERSION:\s*['\"]?([0-9.]+)", ci, re.MULTILINE)
    ci_rust = match.group(1) if match else None
    if pins.get("rust") != ci_rust:
        problems.append(
            f"rust: .tool-versions has {pins.get('rust')!r}, ci.yml RUST_VERSION has {ci_rust!r}"
        )

    workflows = sorted((REPO / ".github" / "workflows").glob("*.yml"))
    for workflow in (w for w in workflows if w.name != "ci.yml"):
        for name, tool in (("PYTHON_VERSION", "python"), ("UV_VERSION", "uv")):
            for value in re.findall(
                rf"^\s*{name}:\s*['\"]?([0-9.]+)", workflow.read_text(), re.MULTILINE
            ):
                if value != pins.get(tool):
                    problems.append(
                        f"{tool}: .tool-versions has {pins.get(tool)!r}, "
                        f"{workflow.name} {name} has {value!r}"
                    )

    foundry = pins.get("foundry")
    for workflow in workflows:
        for value in re.findall(
            r"^\s*FOUNDRY_VERSION:\s*['\"]?([^'\"\s#]+)", workflow.read_text(), re.MULTILINE
        ):
            if value != f"v{foundry}":
                problems.append(
                    f"foundry: .tool-versions has {foundry!r}, "
                    f"{workflow.name} FOUNDRY_VERSION has {value!r} (expected 'v{foundry}')"
                )

    installer = (REPO / "scripts" / "ci" / "install_foundry.sh").read_text()
    if f"[v{foundry}]=" not in installer:
        problems.append(
            f"foundry: .tool-versions has {foundry!r}, "
            f"scripts/ci/install_foundry.sh has no SHA-256 for 'v{foundry}'"
        )

    uv = pins.get("uv")
    match = re.search(r"^\s*UV_VERSION:\s*['\"]?([0-9.]+)", ci, re.MULTILINE)
    ci_uv = match.group(1) if match else None
    if uv != ci_uv:
        problems.append(f"uv: .tool-versions has {uv!r}, ci.yml UV_VERSION has {ci_uv!r}")
    for dockerfile in [REPO / "src" / "riskdesk" / "Dockerfile"]:
        for value in re.findall(r"ghcr\.io/astral-sh/uv:([0-9.]+)", dockerfile.read_text()):
            if value != uv:
                problems.append(
                    f"uv: .tool-versions has {uv!r}, "
                    f"{dockerfile.relative_to(REPO)} copies uv {value!r}"
                )

    for problem in problems:
        print(f"toolchain pin mismatch: {problem}", file=sys.stderr)
    if not problems:
        print(
            f"toolchain pins agree: python {pins['python']}, foundry {foundry}, uv {uv}, "
            f"rust {pins.get('rust')}"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
