"""The domain layer imports only the standard library and itself (hexagonal rule)."""

import ast
import sys
from pathlib import Path

import pytest

DOMAIN = Path(__file__).resolve().parents[2] / "src" / "riskdesk" / "domain"


@pytest.mark.unit
def test_domain_imports_only_stdlib_and_domain():
    offenders = []
    for path in sorted(DOMAIN.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                top = name.split(".")[0]
                if name.startswith("riskdesk.domain") or top in sys.stdlib_module_names:
                    continue
                if top == "__future__":
                    continue
                offenders.append(f"{path.name}: {name}")
    assert DOMAIN.is_dir()
    assert offenders == []
