from pathlib import Path

import pytest


@pytest.mark.unit
def test_python_tests_do_not_embed_live_service_endpoints():
    """Regression guard: live service tests must use explicit env URLs."""
    repo_root = Path(__file__).resolve().parents[2]
    forbidden_fragments = [
        "." + "run.app",
        "." + "gateway.dev",
        "infura" + ".io",
        "rpc." + "sepolia.org",
        "sepolia." + "gateway.tenderly.co",
    ]
    roots = [repo_root / "tests"]
    allowed = {Path(__file__).resolve()}
    offenders = []

    for root in roots:
        for path in root.rglob("*.py"):
            if path in allowed:
                continue
            text = path.read_text()
            if any(fragment in text for fragment in forbidden_fragments):
                offenders.append(path.relative_to(repo_root).as_posix())

    assert offenders == []
