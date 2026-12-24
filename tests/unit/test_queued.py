"""Queued vault changes: the diff and the alert, from vault documents. No fork."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.adapters.evm import EvmReader
from riskdesk.adapters.jsonrpc import ReplayRpc
from riskdesk.guard import Mandate, Move, check_vault_move
from riskdesk.queued import (
    MAX_UINT184,
    ZERO,
    ForkRpc,
    Queued,
    alert_for,
    compare,
    reachable,
    read_queued,
    read_vault,
    unsimulated,
)
from riskdesk.schema.market_config import Vault

REPO = Path(__file__).resolve().parents[2]
RECORDING = REPO / "tests" / "snapshots" / "queued" / "local-metamorpho-v1.1.rpc.json"
VAULT = "0x0dcd1bf9a1b36ce34237eeafef220932846bcd82"
NEW_MARKET = "0xfc15547710b8aea903aee2dd03af273c6d44043085b0576d5145b256a5adbe2a"


@pytest.fixture(scope="module")
def vault() -> Vault:
    return read_vault(EvmReader(ReplayRpc.load(RECORDING), 1, 31), VAULT)


def _change(kind: str, proposed: str, market_id: str | None = None) -> Queued:
    return Queued(
        kind=kind,  # type: ignore[arg-type]
        vault=VAULT,
        block=31,
        valid_at=1_800_000_000,
        current="0",
        proposed=proposed,
        market_id=market_id,
    )


def test_the_same_document_has_no_difference(vault: Vault) -> None:
    assert compare(vault, vault) == []


def test_a_difference_names_its_pointer(vault: Vault) -> None:
    after = vault.model_copy(
        update={"timelock_seconds": vault.timelock_seconds.model_copy(update={"value": 86_400})}
    )
    [difference] = compare(vault, after)
    assert difference.label == "timelock (s)"
    assert difference.pointer == "/timelock_seconds/value"
    assert (difference.before, difference.after) == ("172800", "86400")


def test_reachable_sums_the_withdraw_queue(vault: Vault) -> None:
    assert reachable(vault) == 1000 * 10**18


def test_a_cap_on_a_market_with_a_high_finding_is_high(vault: Vault) -> None:
    report = {
        "findings": [
            {"severity": "high", "rule": "oracle.scale_mismatch"},
            {"severity": "info", "rule": "liveness.no_staleness_guard"},
        ]
    }
    alert = alert_for(_change("cap", str(MAX_UINT184), NEW_MARKET), vault, vault, [], report)
    assert alert.severity == "high"
    assert alert.market_findings == ("high oracle.scale_mismatch",)
    assert "up to no limit" in alert.message
    assert "opens a new market" in alert.message


def test_a_cap_raise_on_a_known_market_is_low(vault: Vault) -> None:
    known = (vault.withdraw_queue.value or [])[0]
    alert = alert_for(_change("cap", "5", known), vault, vault, [], {"findings": []})
    assert alert.severity == "low"
    assert "raises its cap on" in alert.message


def test_removing_the_guardian_is_high(vault: Vault) -> None:
    alert = alert_for(_change("guardian", ZERO), vault, vault, [], None)
    assert alert.severity == "high"
    assert "nobody can veto" in alert.message


def test_a_removal_with_nothing_lost_is_low(vault: Vault) -> None:
    alert = alert_for(_change("removal", "removed", NEW_MARKET), vault, vault, [], None)
    assert alert.severity == "low"
    assert "nothing held there is lost" in alert.message


def test_an_unsimulated_change_still_alerts(vault: Vault) -> None:
    alert = unsimulated(_change("timelock", "86400"), vault, "the fork stopped")
    assert alert.rule == "queued.timelock"
    assert alert.differences == ()
    assert "could not run it (the fork stopped)" in alert.message
    assert alert.executable_at in alert.message


def test_the_alert_id_is_stable(vault: Vault) -> None:
    one = alert_for(_change("timelock", "86400"), vault, vault, [], None)
    two = alert_for(_change("timelock", "86400"), vault, vault, [], None)
    assert one.id == two.id
    assert one.to_json()["id"] == one.id


def test_a_vault_with_nothing_queued_reads_empty(vault: Vault) -> None:
    class Quiet:
        """The recording, with nothing pending and no event."""

        def __init__(self) -> None:
            self.inner = ReplayRpc.load(RECORDING)

        def call(self, method: str, params: list) -> object:
            if method == "eth_getLogs":
                return []
            if method == "eth_call" and params[0]["data"][:10] in ("0x7cc4d9a1", "0x762c31ba"):
                return "0x" + "00" * 64
            if method == "eth_call" and params[0]["data"][:10] == "0xa31be5d6":
                return "0x" + "00" * 64
            return self.inner.call(method, params)

    assert read_queued(EvmReader(Quiet(), 1, 31), vault) == []


def test_the_fork_reader_answers_eth_call_only() -> None:
    class Engine:
        block = 7

        def call_data(self, to: str, data: bytes) -> bytes:
            return b"\x01" * 32

    rpc = ForkRpc(Engine(), 1)  # type: ignore[arg-type]
    assert rpc.call("eth_call", [{"to": VAULT, "data": "0x"}, "0x7"]) == "0x" + "01" * 32
    assert rpc.call("eth_blockNumber", []) == "0x7"
    with pytest.raises(Exception, match="eth_call only"):
        rpc.call("eth_getLogs", [{}])


# ------------------------------------------------------------------- read by check-move


def _alert_line(vault: Vault, kind: str, proposed: str, observed_at: str) -> dict:
    from dataclasses import replace

    alert = alert_for(_change(kind, proposed), vault, vault, [], None)
    return json.loads(json.dumps(replace(alert, observed_at=observed_at).to_json()))


def test_check_move_asks_on_a_queued_change_and_stops_on_a_high_one(vault: Vault) -> None:
    mandate = Mandate.model_validate_json((REPO / "tests/snapshots/guard/mandate.json").read_text())
    now = datetime(2026, 12, 26, tzinfo=UTC)
    alerts = [
        _alert_line(vault, "timelock", "86400", "2026-12-25T00:00:00Z"),  # medium
        _alert_line(vault, "guardian", ZERO, "2026-12-25T00:00:00Z"),  # high
        _alert_line(vault, "timelock", "86400", "2026-11-01T00:00:00Z"),  # too old
    ]
    alerts[2]["rule"] = "queued.timelock"
    move = Move(chain_id=1, vault=VAULT, action="deposit", amount=1)
    answer = check_vault_move(move, mandate, vault.model_dump(mode="json"), {}, alerts, now)
    queued = [c for c in answer.to_json()["reasons"] if c["check"].startswith("vault.queued.")]
    assert [(c["check"], c["verdict"]) for c in queued] == [
        ("vault.queued.timelock", "ask"),
        ("vault.queued.guardian", "stop"),
    ]
    assert answer.verdict == "stop"


def test_check_move_ignores_queued_changes_on_another_vault(vault: Vault) -> None:
    mandate = Mandate.model_validate_json((REPO / "tests/snapshots/guard/mandate.json").read_text())
    alert = _alert_line(vault, "guardian", ZERO, "2026-12-25T00:00:00Z")
    alert["vault"] = "0x" + "ab" * 20
    move = Move(chain_id=1, vault=VAULT, action="deposit", amount=1)
    answer = check_vault_move(
        move,
        mandate,
        vault.model_dump(mode="json"),
        {},
        [alert],
        datetime(2026, 12, 26, tzinfo=UTC),
    )
    assert not [c for c in answer.to_json()["reasons"] if c["check"].startswith("vault.queued.")]
