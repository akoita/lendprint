"""The guardrails check must fail on each thing it exists to stop."""

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "check_guardrails", REPO / "scripts" / "checks" / "check_guardrails.py"
)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

pytestmark = pytest.mark.unit

PINNED = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"


def test_the_repository_passes():
    assert check.main() == 0


@pytest.mark.parametrize(
    "line, expected",
    [
        ("      - uses: actions/checkout@v7", "not pinned to a commit"),
        ("      - uses: actions/checkout@main", "not pinned to a commit"),
        ("        uses: someone/action", "not pinned to a commit"),
        ("          KEY: ${{ secrets.OPENAI_API_KEY }}", "not in ALLOWED_SECRETS"),
        ("          PK: ${{ secrets.DEPLOYER_PRIVATE_KEY }}", "looks like a signing key"),
        ("          MNEMONIC: test test test", "looks like a signing key"),
        ("          X: ${{ vars.SIGNER_ADDRESS }}", "looks like a signing key"),
        ("        image: ghcr.io/foundry-rs/foundry", "not pinned to a version"),
        ("        image: ghcr.io/foundry-rs/foundry:latest", "not pinned to a version"),
    ],
)
def test_a_workflow_line_that_breaks_a_rule_is_reported(line, expected):
    text = f"jobs:\n  a:\n    steps:\n      - uses: {PINNED} # v7\n{line}\n"

    problems = check.workflow_problems("x.yml", text)

    assert any(expected in problem for problem in problems), problems


def test_a_clean_workflow_has_no_problem():
    text = (
        f"jobs:\n  a:\n    steps:\n      - uses: {PINNED}\n      - uses: ./.github/actions/x\n"
        "        env:\n          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n"
        "        image: ghcr.io/foundry-rs/foundry:v1.5.1\n"
    )

    assert check.workflow_problems("x.yml", text) == []


@pytest.mark.parametrize(
    "path, source, expected",
    [
        ("src/riskdesk/x.py", "from eth_account import Account\n", "can sign"),
        ("src/riskdesk/x.py", "import web3\n", "can sign"),
        ("src/riskdesk/x.py", "from Cryptodome.Signature import DSS\n", "can sign"),
        ("src/riskdesk/x.py", "import httpx\n", "open a connection"),
        ("src/riskdesk/x.py", "import os, socket\n", "open a connection"),
        ("src/riskdesk/x.py", "from urllib.request import urlopen\n", "open a connection"),
        ("src/riskdesk/x.py", 'key = os.environ["RISKDESK_PRIVATE_KEY"]\n', "from the environment"),
        ("src/riskdesk/x.py", 'key = os.getenv("MNEMONIC")\n', "from the environment"),
        ("src/riskdesk/app/cli.py", "rpc = JsonRpc(url, local_fork=True)\n", "may write"),
    ],
)
def test_a_source_line_that_breaks_a_rule_is_reported(path, source, expected):
    problems = check.source_problems(path, source)

    assert any(expected in problem for problem in problems), problems


def test_the_listed_modules_may_do_what_they_are_listed_for():
    assert check.source_problems("src/riskdesk/adapters/jsonrpc.py", "import httpx\n") == []
    assert (
        check.source_problems("src/riskdesk/stress/fork.py", "JsonRpc(u, local_fork=True)\n") == []
    )
    assert check.source_problems("src/riskdesk/x.py", "from Cryptodome.Hash import keccak\n") == []
    assert check.source_problems("src/riskdesk/x.py", 'os.environ["RISKDESK_RPC_URL_1"]\n') == []


def test_a_signing_library_cannot_be_declared():
    pyproject = '[project]\ndependencies = ["httpx>=0.28", "eth-account>=0.13"]\n'

    assert "can sign" in check.dependency_problems(pyproject)[0]
    assert check.dependency_problems('[dependency-groups]\ntest = ["web3"]\n')


def test_a_locked_package_without_a_hash_or_from_a_git_source_is_reported():
    good = (
        '[[package]]\nname = "a"\nsource = { registry = "https://pypi.org/simple" }\n'
        'wheels = [{ url = "u", hash = "sha256:00" }]\n'
        '[[package]]\nname = "self"\nsource = { editable = "." }\n'
    )
    no_hash = good.replace(', hash = "sha256:00"', "")
    from_git = '[[package]]\nname = "b"\nsource = { git = "https://example.com/b" }\n'

    assert check.lock_problems(good) == []
    assert "without a sha256 hash" in check.lock_problems(no_hash)[0]
    assert "not an index" in check.lock_problems(from_git)[0]


@pytest.mark.parametrize("ref", [None, "main", "v0.7.21", "37ab942"])
def test_a_plugin_marketplace_must_be_pinned_to_a_full_commit(ref):
    source = {"source": "github", "repo": "o/r"} | ({"ref": ref} if ref else {})
    settings = {"extraKnownMarketplaces": {"m": {"source": source}}}

    assert "not pinned" in check.plugin_problems(json.dumps(settings))[0]


def test_a_plugin_from_an_undeclared_marketplace_is_reported():
    settings = {"extraKnownMarketplaces": {}, "enabledPlugins": {"x@elsewhere": True}}

    assert "nothing pins it" in check.plugin_problems(json.dumps(settings))[0]


def test_an_image_is_pinned_by_tag_or_digest_and_a_build_stage_is_not_an_image():
    assert check.image_problems("f", "python:3.13-slim") == []
    assert check.image_problems("f", "ghcr.io/a/b@sha256:abc") == []
    assert check.image_problems("f", "builder", frozenset({"builder"})) == []
    assert check.image_problems("f", "python")
    assert check.image_problems("f", "localhost:5000/python")
