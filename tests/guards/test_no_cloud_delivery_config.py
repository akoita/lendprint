from pathlib import Path

import pytest

# Cloud delivery belongs in akoita/fusion-prime-iac (AGENTS.md hard rule 6, ADR-001).
FORBIDDEN_NAMES = {"cloudbuild.yaml", "cloudbuild.yml"}
FORBIDDEN_SUFFIXES = {".tf", ".tfvars"}
SKIP_DIRS = {".git", "node_modules", ".venv", "lib"}


@pytest.mark.unit
def test_app_repo_holds_no_cloud_delivery_config():
    """Regression guard: Cloud Build and Terraform files live in fusion-prime-iac."""
    repo_root = Path(__file__).resolve().parents[2]
    offenders = [
        path.relative_to(repo_root).as_posix()
        for path in repo_root.rglob("*")
        if path.is_file()
        and not SKIP_DIRS.intersection(path.relative_to(repo_root).parts)
        and (path.name in FORBIDDEN_NAMES or path.suffix in FORBIDDEN_SUFFIXES)
    ]
    assert offenders == []
