"""The change watch: snapshots kept append-only, compared field by field, alerts sent once."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.adapters.notifiers import OutboxNotifier
from riskdesk.app.cli import main
from riskdesk.watch import NotAReport, SnapshotStore, compare, issue_text, run

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
#: The approved report on cbBTC / USDC: a real market with every document read.
STORED = next((REPO / "reports" / "1").glob("0x64d65c9a*/*.json"))
NOW = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)
NEW_ORACLE = "0x" + "ab" * 20
NEW_KEY = "0x" + "cd" * 20


def _report(block: int | None = None) -> dict:
    report = json.loads(STORED.read_text())
    if block is not None:
        report["block"] = block
        for document in report["documents"].values():
            if isinstance(document, dict) and "block" in document:
                document["block"] = block
    return report


def _later(**changes: object) -> dict:
    """The stored report as it would read 7,200 blocks later, with the named changes."""
    report = _report(_report()["block"] + 7200)
    market = report["documents"]["market"]
    if "oracle" in changes:
        market["oracle"]["address"] = changes["oracle"]
        market["oracle"]["code_hash"]["value"] = "0x" + "11" * 32
    if "implementation" in changes:
        market["collateral_token"]["proxy"]["implementation"]["value"] = changes["implementation"]
    if "blacklister" in changes:
        for controller in report["documents"]["control"]["controllers"]:
            if controller["role"] == "blacklister":
                controller["account"]["address"] = changes["blacklister"]
    if "supply_factor" in changes:
        state = market["state"]["total_supply_assets"]
        state["value"] = str(int(int(state["value"]) * float(changes["supply_factor"])))
    if "drop_finding" in changes:
        report["findings"] = [f for f in report["findings"] if f["rule"] != changes["drop_finding"]]
    if "without" in changes:
        report["documents"][str(changes["without"])] = None
    if "paused" in changes:
        market["collateral_token"]["paused"]["value"] = True
    return report


def _write(tmp_path: Path, name: str, report: dict) -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(report))
    return path


def _sent(outbox: Path) -> list[dict]:
    return [json.loads(line) for line in outbox.read_text().splitlines()] if outbox.exists() else []


@pytest.fixture
def watch(tmp_path):
    """Run the watch on reports, in order, against one snapshot directory and one outbox."""
    store, outbox = SnapshotStore(tmp_path / "snapshots"), tmp_path / "outbox.jsonl"

    def go(*reports: dict, floor: str = "medium", move: float = 0.25):
        paths = [_write(tmp_path, f"in-{i}-{r['block']}", r) for i, r in enumerate(reports)]
        return run(paths, store, [OutboxNotifier(outbox)], NOW, floor=floor, move_fraction=move)

    return go, store, outbox


def test_a_first_snapshot_has_nothing_to_compare_with(watch):
    go, store, outbox = watch
    result = go(_report())
    assert result.alerts == [] and _sent(outbox) == []
    assert result.first == [(1, _report()["market_id"])]
    assert len(store.blocks(1, _report()["market_id"])) == 1


def test_an_oracle_swap_gives_exactly_one_alert_of_high_severity(watch):
    go, _, outbox = watch
    go(_report())
    result = go(_later(oracle=NEW_ORACLE))
    assert [(a.rule, a.severity) for a in result.alerts] == [("watch.oracle_replaced", "high")]
    (sent,) = _sent(outbox)
    assert sent["rule"] == "watch.oracle_replaced" and sent["severity"] == "high"
    assert NEW_ORACLE in sent["message"] and "cbBTC" in sent["message"]


def test_unchanged_state_gives_no_alert(watch):
    go, _, outbox = watch
    go(_report())
    assert go(_later()).alerts == []
    assert go(_later()).alerts == []  # the same snapshot again
    assert _sent(outbox) == []


def test_running_again_on_the_same_change_does_not_alert_twice(watch):
    go, _, outbox = watch
    go(_report())
    go(_later(oracle=NEW_ORACLE))
    again = go(_later(oracle=NEW_ORACLE))
    assert again.alerts == [] and len(again.repeated) == 1
    assert len(_sent(outbox)) == 1


def test_an_alert_links_the_two_snapshots_it_compared(watch):
    go, store, outbox = watch
    go(_report())
    (alert,) = go(_later(oracle=NEW_ORACLE)).alerts
    before, after = _report()["block"], _report()["block"] + 7200
    assert (alert.previous_block, alert.current_block) == (before, after)
    assert Path(alert.previous_snapshot).exists() and Path(alert.current_snapshot).exists()
    (sent,) = _sent(outbox)
    assert [e["block"] for e in sent["evidence"][:2]] == [before, after]
    assert {e["block"] for e in sent["evidence"]} == {before, after}
    assert sent["evidence"][0]["call"].endswith("/documents/market/oracle/address")
    (logged,) = store.ledger()
    assert logged["id"] == alert.id and logged["sent"] is True
    assert logged["previous_snapshot"].endswith(f"{before}.json")


def test_snapshots_are_append_only(watch):
    go, store, _ = watch
    go(_report())
    kept = store.path(1, _report()["market_id"], _report()["block"]).read_text()
    changed = _report()
    changed["documents"]["market"]["oracle"]["address"] = NEW_ORACLE
    with pytest.raises(FileExistsError, match="append-only"):
        go(changed)
    assert store.path(1, _report()["market_id"], _report()["block"]).read_text() == kept


def test_changes_are_classified(watch):
    go, _, _ = watch
    go(_report())
    result = go(_later(implementation=NEW_KEY, blacklister=NEW_KEY, paused=True))
    assert {a.rule: a.severity for a in result.alerts} == {
        "watch.implementation_upgraded": "high",
        "watch.role_holder_changed": "high",
        "watch.token_paused": "high",
    }
    roles = next(a for a in result.alerts if a.rule == "watch.role_holder_changed")
    assert [c.label for c in roles.changes] == ["holder of blacklister (freeze)"]


def test_supply_that_moved_past_the_fraction_alerts_and_a_small_move_does_not(watch):
    go, _, _ = watch
    go(_report())
    assert go(_later(supply_factor=1.1)).alerts == []
    go2 = compare(_report(), _later(supply_factor=0.5), move_fraction=0.25)
    assert [(a.rule, a.severity) for a in go2] == [("watch.supply_moved", "medium")]
    assert "50.0%" in go2[0].message


def test_a_finding_that_cleared_is_recorded_but_stays_under_the_floor(watch):
    go, store, outbox = watch
    go(_report())
    result = go(_later(drop_finding="control.single_key_freeze"))
    assert result.alerts == []
    assert {a.rule for a in result.below_floor} == {"watch.finding_cleared"}
    assert _sent(outbox) == []
    assert [row["sent"] for row in store.ledger()] == [False] * len(result.below_floor)


def test_a_finding_that_appeared_alerts_at_its_own_severity():
    old = _later(drop_finding="control.single_key_freeze")
    alerts = compare(old, _later(), move_fraction=0.25)
    assert {(a.rule, a.severity) for a in alerts} == {("watch.finding_appeared", "medium")}
    assert all("control.single_key_freeze" in a.message for a in alerts)


def test_a_document_that_is_no_longer_read_is_an_alert_not_silence(watch):
    go, _, _ = watch
    go(_report())
    result = go(_later(without="control"))
    assert ("watch.document_missing", "high") in {(a.rule, a.severity) for a in result.alerts}


def test_a_file_that_is_not_a_report_is_refused(tmp_path):
    path = tmp_path / "x.json"
    path.write_text(json.dumps({"kind": "market"}))
    with pytest.raises(NotAReport):
        run([path], SnapshotStore(tmp_path / "s"), [], NOW)


def test_compare_does_not_change_its_inputs():
    old, new = _report(), _later(oracle=NEW_ORACLE)
    kept = copy.deepcopy((old, new))
    compare(old, new, move_fraction=0.25)
    assert (old, new) == kept


def _cli(tmp_path: Path, monkeypatch, *reports: dict) -> tuple[int, Path]:
    outbox = tmp_path / "outbox.jsonl"
    monkeypatch.setenv("RISKDESK_OUTBOX", str(outbox))
    monkeypatch.delenv("RISKDESK_WEBHOOK_URL", raising=False)
    paths = [str(_write(tmp_path, f"cli-{i}", r)) for i, r in enumerate(reports)]
    code = main(
        ["watch", *paths, "--snapshots", str(tmp_path / "snapshots"), "--at", NOW.isoformat()]
    )
    return code, outbox


def test_the_command_exits_1_when_it_alerts_and_0_when_nothing_changed(
    tmp_path, monkeypatch, capsys
):
    assert _cli(tmp_path, monkeypatch, _report())[0] == 0
    capsys.readouterr()
    code, outbox = _cli(tmp_path, monkeypatch, _later(oracle=NEW_ORACLE))
    assert code == 1 and len(_sent(outbox)) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary["alerts"][0]["rule"] == "watch.oracle_replaced"
    assert _cli(tmp_path, monkeypatch, _later(oracle=NEW_ORACLE))[0] == 0


def test_a_failed_run_is_itself_reported(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    outbox = tmp_path / "outbox.jsonl"
    monkeypatch.setenv("RISKDESK_OUTBOX", str(outbox))
    monkeypatch.delenv("RISKDESK_WEBHOOK_URL", raising=False)
    code = main(["watch", str(bad), "--snapshots", str(tmp_path / "s"), "--at", NOW.isoformat()])
    assert code == 3
    (sent,) = _sent(outbox)
    assert sent["rule"] == "watch.run_failed" and sent["severity"] == "high"
    assert "bad.json" in sent["message"]
    assert "bad.json" in capsys.readouterr().err


def test_an_alert_becomes_an_issue_whose_title_holds_no_text_from_the_chain(tmp_path):
    old = _report()
    new = _later(oracle=NEW_ORACLE)
    old["collateral"] = new["collateral"] = "[x](http://e) @all `|"
    (alert,) = [a for a in compare(old, new) if a.rule == "watch.oracle_replaced"]

    title, body = issue_text(alert, "https://example.org/tree/watch-snapshots/")

    assert title == (
        f"Change watch: watch.oracle_replaced on {old['market_id'][:10]} "
        f"(chain 1, block {new['block']})"
    )
    outside, inside = body.split("```text")[0], body.split("```text")[1].split("```")[0]
    assert "@all" in inside and "@all" not in outside + body.split("```")[-1]
    assert f"/1/{old['market_id']}/{old['block']}.json" in body
    assert f"Alert id `{alert.id}`" in body

    paths = [_write(tmp_path, "old", old), _write(tmp_path, "new", new)]
    argv = ["watch", *map(str, paths), "--snapshots", str(tmp_path / "s")]
    assert main([*argv, "--issues", str(tmp_path / "issues")]) == 1
    written = {p.name for p in (tmp_path / "issues").iterdir()}
    assert f"{alert.id}.md" in written
