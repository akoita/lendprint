from pathlib import Path

import pytest


@pytest.mark.unit
def test_tests_do_not_use_bare_time_sleep():
    """Regression guard: tests must use shared wait helpers."""
    repo_root = Path(__file__).resolve().parents[2]
    allowed = {
        repo_root / "tests" / "common" / "waiting.py",
        Path(__file__).resolve(),
    }
    bare_sleep = "time." + "sleep("
    offenders = []

    roots = [repo_root / "tests"]

    for root in roots:
        for path in root.rglob("*.py"):
            if path in allowed:
                continue
            if bare_sleep in path.read_text():
                offenders.append(path.relative_to(repo_root).as_posix())

    assert offenders == []
