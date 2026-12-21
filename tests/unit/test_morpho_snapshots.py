"""Replay recorded mainnet and Base chain state and compare the reader's output byte for byte.

The recordings come from ``python -m tests.snapshots.record``. A replay answers only the
requests that were recorded, so a reader change that adds, drops or reorders a read
shows up here as a missing request or a changed document.
"""

import json
from pathlib import Path

import pytest

from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.app.services import morpho_at
from riskdesk.schema.market_config import Market, Vault, VaultV2, dumps
from tests.snapshots.record import HERE, SNAPSHOTS, path_for

pytestmark = pytest.mark.unit

RECORDINGS = sorted(HERE.glob("*/*.rpc.json"))


def _read(recording: Path) -> tuple[dict, str]:
    meta = json.loads(recording.read_text())
    reader = morpho_at(ReplayRpc(meta["requests"]), meta["chain_id"], meta["block"])
    document = (
        reader.market(meta["target"]) if meta["kind"] == "market" else reader.vault(meta["target"])
    )
    return meta, dumps(document)


def test_every_listed_snapshot_is_recorded_and_nothing_else():
    listed = {path_for(c, k, t).with_suffix(".rpc.json") for c, k, t, _ in SNAPSHOTS}
    assert listed == set(RECORDINGS)
    assert len([s for s in SNAPSHOTS if s[1] == "market"]) >= 10


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda p: p.name.removesuffix(".rpc.json"))
def test_replay_reproduces_the_recorded_document_byte_for_byte(recording):
    meta, output = _read(recording)
    expected = recording.with_name(
        recording.name.replace(".rpc.json", ".expected.json")
    ).read_text()
    assert output == expected
    kind = json.loads(expected).get("kind")
    model = Market if meta["kind"] == "market" else VaultV2 if kind == "morpho_vault_v2" else Vault
    assert dumps(model.model_validate_json(expected)) == expected  # valid against the schema


def _snapshot(chain_id: int, kind: str, why: str):
    for c, k, target, reason in SNAPSHOTS:
        if c == chain_id and k == kind and why in reason:
            return json.loads(path_for(c, k, target).with_suffix(".expected.json").read_text())
    raise AssertionError(f"no {kind} snapshot on chain {chain_id} described as {why!r}")


def test_the_snapshots_cover_the_oracle_shapes_the_issue_names():
    composite = _snapshot(1, "market", "composite")["oracle"]
    assert len(composite["feeds"]) + len(composite["vaults"]) >= 2
    fixed = _snapshot(1, "market", "fixed price")["oracle"]
    assert fixed["fixed_price"] == fixed["fixed_price"] | {"status": "ok", "value": True}
    v1 = _snapshot(1, "market", "V1 oracle")["oracle"]
    assert v1["kind"] == "morpho_chainlink_v1"
    custom = _snapshot(1, "market", "does not know")["oracle"]
    assert custom["kind"] == "unknown" and custom["fixed_price"]["status"] == "unknown"
    assert custom["fixed_price"]["evidence"], "unknown must carry the raw evidence"
