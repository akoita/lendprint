"""Repo guard: a mock oracle in a deploy script must carry a MOCK: flag.

Hard rule 2 (no silent partial features): any script that deploys a mock or test-double
price oracle states it on the line above, so it is never mistaken for a real price source.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MOCK_ORACLE = re.compile(r"new\s+\w*(Mock|Test)\w*Oracle\s*\(")


SKIPPED_DIRS = {"lib", "out", "cache", "broadcast", "node_modules"}


def _unflagged_mock_oracles(repo_root: Path) -> list[str]:
    offenders = []
    for path in sorted((repo_root / "contracts").rglob("*.s.sol")):
        if not path.is_file() or SKIPPED_DIRS.intersection(path.relative_to(repo_root).parts):
            continue
        lines = path.read_text().splitlines()
        for number, line in enumerate(lines):
            if not MOCK_ORACLE.search(line):
                continue
            previous = lines[number - 1] if number else ""
            if "MOCK:" not in line and "MOCK:" not in previous:
                offenders.append(f"{path.relative_to(repo_root).as_posix()}:{number + 1}")
    return offenders


@pytest.mark.unit
def test_deploy_scripts_flag_every_mock_oracle():
    assert _unflagged_mock_oracles(REPO_ROOT) == []


@pytest.mark.unit
def test_guard_catches_an_unflagged_mock(tmp_path):
    script = tmp_path / "contracts" / "Deploy.s.sol"
    script.parent.mkdir()
    script.write_text(
        "contract D {\n    function run() external {\n        new MockPriceOracle();\n    }\n}\n"
    )
    assert _unflagged_mock_oracles(tmp_path) == ["contracts/Deploy.s.sol:3"]

    script.write_text(
        script.read_text().replace("        new", "        // MOCK: test only\n        new")
    )
    assert _unflagged_mock_oracles(tmp_path) == []
