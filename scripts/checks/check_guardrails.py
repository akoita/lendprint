#!/usr/bin/env python3
"""Guardrails around the risk desk and the agents that read it.

The risk desk reads public chain state and writes reports. This guard fails when a
change would let it, or a workflow that runs it, do anything else:

  keys      no workflow names a secret outside ALLOWED_SECRETS, and none names a signing
            key; the risk desk imports no signing library and reads no key from its
            environment
  writes    only src/riskdesk/stress/fork.py builds a JSON-RPC client that may send a write,
            and only to a fork on the same machine
  network   only NETWORK_MODULES open a connection
  pins      every action is pinned to a commit, every container image to a version,
            every locked Python package to a hash, the agent plugin marketplace to a commit

Uses only the standard library. Threat model: docs/02_Architecture/security/THREAT_MODEL.md
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

#: Secrets a workflow may name. Adding one is a reviewed change to this file.
ALLOWED_SECRETS = frozenset({"GITHUB_TOKEN", "RISKDESK_ARCHIVE_RPC_URL_1"})
KEY_SHAPED = re.compile(
    r"PRIVATE_?KEY|MNEMONIC|SEED_?PHRASE|SIGNER|SIGNING|DEPLOYER|KEYSTORE|WALLET", re.IGNORECASE
)
SIGNING_LIBRARIES = frozenset(
    {"eth_account", "eth_keys", "web3", "coincurve", "ecdsa", "secp256k1", "nacl", "ape"}
)
SIGNING_SUBMODULES = ("Cryptodome.PublicKey", "Cryptodome.Signature")
#: The modules of the risk desk that may open a connection, and what for.
NETWORK_MODULES = {
    "src/riskdesk/adapters/jsonrpc.py": "JSON-RPC reads",
    "src/riskdesk/adapters/morpho_api.py": "the Morpho API, to list markets",
    "src/riskdesk/adapters/notifiers.py": "the findings webhook",
    "src/riskdesk/adapters/openai_responses.py": "the model provider, for the analyst only",
    "src/riskdesk/stress/fork.py": "the Anvil fork on this machine",
    "src/riskdesk/stress/relay.py": "the read-only relay Anvil forks from, on this machine",
}
NETWORK_IMPORTS = frozenset(
    {"httpx", "socket", "ssl", "urllib.request", "http.client", "http.server", "requests"}
)
NETWORK_ROOTS = frozenset({"aiohttp", "websockets", "smtplib", "ftplib"})
LOCAL_FORK_MODULE = "src/riskdesk/stress/fork.py"

_IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+(?:\s*,\s*[\w.]+)*))", re.M)
_USES = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)", re.M)
_SECRET = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)")
_NAME = re.compile(r"\b(?:secrets|vars|env)\.([A-Za-z_][A-Za-z0-9_]*)|^\s*([A-Z][A-Z0-9_]+):", re.M)
_IMAGE = re.compile(r"^\s*(?:image:|FROM|COPY\s+--from=)\s*([^\s]+)", re.M)
_ENV_READ = re.compile(r"""(?:environ(?:\.get)?|getenv|env\.get)\s*[\[(]\s*f?["']([^"']+)["']""")
_COMMIT = re.compile(r"[0-9a-f]{40}")


def imports(source: str) -> set[str]:
    """Every module a Python source imports, as written."""
    found: set[str] = set()
    for one, many in _IMPORT.findall(source):
        found.update(name.strip() for name in (one or many).split(","))
    return found


def workflow_problems(name: str, text: str) -> list[str]:
    problems = []
    for uses in _USES.findall(text):
        if uses.startswith("./"):
            continue
        ref = uses.rpartition("@")[2] if "@" in uses else ""
        if not _COMMIT.fullmatch(ref):
            problems.append(f"{name}: `uses: {uses}` is not pinned to a commit")
    for secret in sorted(set(_SECRET.findall(text))):
        if secret not in ALLOWED_SECRETS:
            problems.append(
                f"{name}: names the secret {secret}, which is not in ALLOWED_SECRETS "
                "(scripts/checks/check_guardrails.py)"
            )
    for match in _NAME.finditer(text):
        variable = match.group(1) or match.group(2)
        if KEY_SHAPED.search(variable):
            problems.append(f"{name}: {variable} looks like a signing key")
    for image in _IMAGE.findall(text):
        problems.extend(image_problems(name, image))
    return sorted(set(problems))


def image_problems(where: str, image: str, stages: frozenset[str] = frozenset()) -> list[str]:
    """``stages`` are the build stages the file names itself (``FROM x AS stage``)."""
    if image.startswith("$") or image in stages or image == "scratch" or "@sha256:" in image:
        return []
    last = image.rpartition("/")[2]
    tag = last.rpartition(":")[2] if ":" in last else ""
    if not tag or tag == "latest":
        return [f"{where}: image {image} is not pinned to a version"]
    return []


def lock_problems(text: str) -> list[str]:
    """Every package that comes from an index must carry a hash for each file."""
    problems = []
    for package in tomllib.loads(text).get("package", []):
        source = package.get("source", {})
        if "registry" not in source:
            if set(source) & {"editable", "virtual"}:
                continue
            problems.append(f"uv.lock: {package['name']} comes from {source}, not an index")
            continue
        files = [package["sdist"]] if "sdist" in package else []
        files += package.get("wheels", [])
        if not files or any(not str(f.get("hash", "")).startswith("sha256:") for f in files):
            problems.append(f"uv.lock: {package['name']} has a file without a sha256 hash")
    return problems


def dependency_problems(pyproject: str) -> list[str]:
    declared = tomllib.loads(pyproject)
    names = list(declared.get("project", {}).get("dependencies", []))
    for group in declared.get("dependency-groups", {}).values():
        names += [entry for entry in group if isinstance(entry, str)]
    problems = []
    for requirement in names:
        name = re.split(r"[\s<>=!~\[;]", requirement, maxsplit=1)[0].lower().replace("-", "_")
        if name in SIGNING_LIBRARIES:
            problems.append(f"pyproject.toml: {requirement} can sign transactions")
    return problems


def source_problems(path: str, source: str) -> list[str]:
    """What one file of the risk desk does that it may not."""
    problems = []
    imported = imports(source)
    for module in sorted(imported):
        root = module.split(".")[0]
        if root in SIGNING_LIBRARIES or module.startswith(SIGNING_SUBMODULES):
            problems.append(f"{path}: imports {module}, which can sign")
        opens = module in NETWORK_IMPORTS or root in NETWORK_ROOTS | {"httpx", "requests"}
        if opens and path not in NETWORK_MODULES:
            problems.append(
                f"{path}: imports {module}; only the modules in NETWORK_MODULES "
                "(scripts/checks/check_guardrails.py) open a connection"
            )
    for variable in _ENV_READ.findall(source):
        if KEY_SHAPED.search(variable):
            problems.append(f"{path}: reads {variable} from the environment")
    if re.search(r"local_fork\s*=\s*True", source) and path != LOCAL_FORK_MODULE:
        problems.append(f"{path}: builds a client that may write; only {LOCAL_FORK_MODULE} may")
    return problems


def plugin_problems(settings: str) -> list[str]:
    """Agent plugins come from marketplaces pinned to a commit."""
    parsed = json.loads(settings)
    marketplaces = parsed.get("extraKnownMarketplaces", {})
    problems = []
    for name, entry in sorted(marketplaces.items()):
        source = entry.get("source", {})
        pin = str(source.get("ref", "")) if source.get("source") in ("github", "git") else ""
        if not _COMMIT.fullmatch(pin):
            problems.append(
                f".claude/settings.json: marketplace {name} is not pinned: "
                "set source.ref to a full commit SHA"
            )
    for plugin, enabled in sorted(parsed.get("enabledPlugins", {}).items()):
        if enabled and plugin.rpartition("@")[2] not in marketplaces:
            problems.append(
                f".claude/settings.json: plugin {plugin} is enabled from a marketplace "
                "this file does not declare, so nothing pins it"
            )
    return problems


def main() -> int:
    problems: list[str] = []
    for workflow in sorted((REPO / ".github" / "workflows").glob("*.y*ml")):
        problems += workflow_problems(f".github/workflows/{workflow.name}", workflow.read_text())
    for relative in ("docker-compose.yml", "src/riskdesk/Dockerfile"):
        text = (REPO / relative).read_text()
        stages = frozenset(re.findall(r"^\s*FROM\s+\S+\s+AS\s+(\S+)", text, re.M | re.I))
        for image in _IMAGE.findall(text):
            problems += image_problems(relative, image, stages)
    problems += lock_problems((REPO / "uv.lock").read_text())
    problems += dependency_problems((REPO / "pyproject.toml").read_text())
    for path in sorted((REPO / "src" / "riskdesk").rglob("*.py")):
        problems += source_problems(path.relative_to(REPO).as_posix(), path.read_text())
    for listed in NETWORK_MODULES:
        if not (REPO / listed).exists():
            problems.append(f"NETWORK_MODULES lists {listed}, which does not exist")
    problems += plugin_problems((REPO / ".claude" / "settings.json").read_text())

    if problems:
        print("Guardrails check failed:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print("Guardrails hold: no signing key, read-only network clients, pinned dependencies.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
