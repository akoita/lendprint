"""The published site: only approved reports, valid JSON, and pages a person can read."""

import json
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import jsonschema
import pytest

from riskdesk.app.cli import main
from riskdesk.report import DISCLAIMER, MarketReport, approve, build
from riskdesk.schema.market_config import dumps
from riskdesk.site import CSS, STALE_DAYS, block_time, build_site

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
BACKTEST = REPO / "tests" / "snapshots" / "backtest"
HEALTHY = BACKTEST / "1-24852769"
STRESS = REPO / "tests" / "snapshots" / "stress" / "1-26495642"
NOW = datetime(2026, 12, 21, 1, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)
IDS = sorted(path.stem.removeprefix("market-") for path in HEALTHY.glob("market-*.json"))
HOSTILE = "<script>alert(1)</script>"


def _documents(tmp_path: Path, market: str, **changes: object) -> Path:
    """A copy of one stored market's documents, with stress results and optional changes.

    The stress results are the stored run of another market, renamed and relabelled: a
    fixture for the page layout, not a claim about this market.
    """
    directory = tmp_path / f"documents-{len(list(tmp_path.glob('documents-*')))}"
    directory.mkdir()
    document = json.loads((HEALTHY / f"market-{market}.json").read_text())
    for path in HEALTHY.glob("*.json"):
        if market in path.name or document["collateral_token"]["address"] in path.name:
            (directory / path.name).write_text(path.read_text())
    for feed in document["oracle"]["feeds"]:
        source = HEALTHY / f"feed-{feed['address']}.json"
        if source.exists():
            (directory / source.name).write_text(source.read_text())
    for path in STRESS.glob("stress-*.json"):
        result = json.loads(path.read_text()) | {"market_id": market}
        scenario = result["scenario"]["name"]
        (directory / f"stress-{market}-{scenario}.json").write_text(json.dumps(result))
    if "symbol" in changes:
        document["collateral_token"]["symbol"]["value"] = changes["symbol"]
    if "block" in changes:
        document["block"] = changes["block"]
    (directory / f"market-{market}.json").write_text(json.dumps(document))
    return directory


def _report(tmp_path: Path, market: str, approved: bool = True, **changes: object) -> MarketReport:
    report = build(_documents(tmp_path, market, **changes), market, NOW)
    return approve(report, "Ada", NOW) if approved else report


def _write(reports: Path, name: str, report: MarketReport) -> Path:
    reports.mkdir(exist_ok=True)
    path = reports / f"{name}.json"
    path.write_text(dumps(report))
    return path


@pytest.fixture
def site(tmp_path):
    """Three approved markets (one with a hostile symbol), one draft, one changed after approval."""
    reports = tmp_path / "reports"
    _write(reports, "a", _report(tmp_path, IDS[0]))
    _write(reports, "b", _report(tmp_path, IDS[1], symbol=HOSTILE))
    _write(reports, "c-old", _report(tmp_path, IDS[2]))
    newer = build(_documents(tmp_path, IDS[2], block=24_900_000), IDS[2], LATER)
    newer = newer.model_copy(update={"findings": newer.findings[1:]})
    _write(reports, "c-new", approve(newer, "Ada", LATER))
    _write(reports, "draft", _report(tmp_path, IDS[3], approved=False))
    changed = _report(tmp_path, IDS[4])
    _write(reports, "changed", changed.model_copy(update={"findings": []}))
    out = tmp_path / "site"
    built = build_site(reports, out, LATER, BACKTEST / "scoreboard.json")
    return out, built


def _texts(out: Path) -> dict[str, str]:
    return {str(p.relative_to(out)): p.read_text() for p in out.rglob("*") if p.is_file()}


def test_a_draft_cannot_reach_the_site(site):
    out, built = site
    assert (built.markets, built.reports) == (3, 4)
    reasons = {Path(path).stem: reason for path, reason in built.skipped.items()}
    assert reasons == {
        "draft": "it is a draft: no one has approved it",
        "changed": "its content changed after it was approved",
    }
    # The backtest names its 50 healthy markets on its own account; look everywhere else.
    files = {name: text for name, text in _texts(out).items() if "backtest" not in name}
    everything = "\n".join(files.values())
    for hidden in (IDS[3], IDS[4]):
        assert hidden not in everything
    for shown in IDS[:3]:
        assert shown in everything


def test_a_file_that_is_not_a_report_stops_the_build(tmp_path, capsys):
    reports = tmp_path / "reports"
    _write(reports, "a", _report(tmp_path, IDS[0]))
    (reports / "notes.json").write_text('{"kind": "something else"}')
    with pytest.raises(ValueError, match="notes.json is not a market report"):
        build_site(reports, tmp_path / "site", NOW)
    assert main(["site", str(reports), "--out", str(tmp_path / "site")]) == 3
    assert "cannot build the site" in capsys.readouterr().err


def test_published_json_validates_against_the_published_schema(site):
    out, _built = site
    schema = json.loads((out / "api/v1/schema/market-report.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    reports = sorted((out / "api/v1/markets").rglob("*.json"))
    assert len(reports) == 3 + 4  # the latest of each market, and each report by block
    for path in reports:
        document = json.loads(path.read_text())
        jsonschema.validate(document, schema)
        assert document["status"] == "approved"


def test_the_index_lists_each_market_once_with_its_latest_report(site):
    out, _ = site
    index = json.loads((out / "api/v1/index.json").read_text())
    assert index["disclaimer"] == DISCLAIMER and index["schema"].endswith(".schema.json")
    assert [m["market_id"] for m in index["markets"]].count(IDS[2]) == 1
    market = next(m for m in index["markets"] if m["market_id"] == IDS[2])
    assert market["block"] == 24_900_000
    assert [h["block"] for h in market["history"]] == [24852769, 24_900_000]
    for entry in index["markets"]:
        latest = json.loads((out / "api/v1" / entry["report"]).read_text())
        assert latest["block"] == entry["block"] and latest["severity"] == entry["severity"]
        for past in entry["history"]:
            assert (out / "api/v1" / past["report"]).exists()
    assert (out / "api/v1" / index["backtest"]).exists()


def test_every_page_states_what_it_is_and_market_pages_state_the_block_and_rule_set(site):
    out, _ = site
    pages = {name: text for name, text in _texts(out).items() if name.endswith(".html")}
    assert len(pages) == 1 + 3 + 1  # index, three markets, backtest
    for text in pages.values():
        assert "It is not financial, legal or investment advice." in text
        assert "Site generated 2026-12-22 01:00 UTC" in text
    page = pages[f"markets/1-{IDS[0]}/index.html"]
    for stated in ("Computed at block", "24852769", "Report generated", "2026-12-21 01:00 UTC"):
        assert stated in page
    assert "oracle 1.3.0" in page and "Approved by" in page and "Ada" in page
    assert "Stress results" in page and "price-down-50" in page


def test_the_change_history_says_what_changed_between_reports(site):
    out, _ = site
    page = (out / f"markets/1-{IDS[2]}/index.html").read_text()
    assert "First published report" in page and "gone: <code>" in page
    assert page.index("Block 24900000") < page.index("Block 24852769")  # newest first


def test_text_from_the_chain_is_shown_as_text_never_as_markup(site):
    out, _ = site
    pages = [text for name, text in _texts(out).items() if name.endswith(".html")]
    assert any("&lt;script&gt;alert(1)&lt;/script&gt;" in text for text in pages)
    assert not any("<script" in text.lower() for text in pages)


class _Outline(HTMLParser):
    """What an accessibility review reads off a page's markup."""

    def __init__(self):
        super().__init__()
        self.lang = None
        self.viewport = self.has_title = self.has_main = False
        self.headings: list[int] = []
        self.links: list[tuple[str, str]] = []
        self.ids: set[str] = set()
        self.problems: list[str] = []
        self._link: list[str] | None = None
        self._href = ""
        self._table: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        if "style" in a or tag in ("script", "img", "iframe"):
            self.problems.append(f"<{tag}> is not expected on these pages")
        if tag == "html":
            self.lang = a.get("lang")
        elif tag == "meta" and a.get("name") == "viewport":
            self.viewport = "width=device-width" in a.get("content", "")
        elif tag == "title":
            self.has_title = True
        elif tag == "main":
            self.has_main = True
        elif re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        elif tag == "a":
            self._link, self._href = [], a.get("href", "")
        elif tag == "table":
            self._table = {"caption": False, "bad_th": 0}
        elif tag == "caption" and self._table is not None:
            self._table["caption"] = True
        elif tag == "th" and self._table is not None and a.get("scope") not in ("col", "row"):
            self._table["bad_th"] += 1

    def handle_data(self, data):
        if self._link is not None:
            self._link.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._link is not None:
            self.links.append((self._href, "".join(self._link).strip()))
            self._link = None
        elif tag == "table" and self._table is not None:
            if not self._table["caption"]:
                self.problems.append("a table has no caption")
            if self._table["bad_th"]:
                self.problems.append("a table header has no scope")
            self._table = None


def test_pages_have_the_structure_assistive_technology_needs(site):
    out, _ = site
    for path in sorted(out.rglob("*.html")):
        outline = _Outline()
        outline.feed(path.read_text())
        where = str(path.relative_to(out))
        assert outline.problems == [], where
        assert outline.lang == "en" and outline.viewport and outline.has_title, where
        assert outline.has_main and "main" in outline.ids, where
        assert outline.headings.count(1) == 1 and outline.headings[0] == 1, where
        steps = zip(outline.headings, outline.headings[1:], strict=False)
        assert all(later <= earlier + 1 for earlier, later in steps), where
        for href, text in outline.links:
            assert text, f"{where}: a link to {href} has no text"
            assert not re.match(r"[a-z]+:", href), f"{where}: {href} leaves the site"
            target = href.split("#")[0]
            assert not target or (path.parent / target).resolve().exists(), f"{where}: {href}"


def _luminance(colour: str) -> float:
    if len(colour) == 4:
        colour = "#" + "".join(c * 2 for c in colour[1:])
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_every_text_colour_meets_wcag_aa_contrast_in_light_and_dark():
    light, dark = CSS.split("@media (prefers-color-scheme:dark)")
    for name, sheet in (("light", light), ("dark", dark.split("*{box-sizing")[0])):
        colours = dict(re.findall(r"--([a-z]+):(#[0-9a-f]{3,6})", sheet))
        assert len(colours) == 12, name
        text = [c for c in colours if c not in ("bg", "box", "line")]
        for colour in text:
            for surface in ("bg", "box"):
                ratio = _contrast(colours[colour], colours[surface])
                assert ratio >= 4.5, f"{name}: {colour} on {surface} is {ratio:.2f}"


def test_site_command_writes_the_site_and_names_what_it_left_out(tmp_path, capsys):
    reports = tmp_path / "reports"
    _write(reports, "a", _report(tmp_path, IDS[0]))
    draft = _write(reports, "draft", _report(tmp_path, IDS[3], approved=False))
    out = tmp_path / "site"
    assert main(["site", str(reports), "--out", str(out), "--generated-at", "2026-12-22"]) == 0
    err = capsys.readouterr().err
    assert f"not published: {draft}: it is a draft" in err
    assert "1 markets from 1 approved reports" in err and "1 report files not published" in err
    assert (out / "index.html").exists() and not (out / "backtest").exists()


def test_an_empty_site_says_so_and_still_publishes_the_schema(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    out = tmp_path / "site"
    built = build_site(reports, out, NOW)
    assert built.markets == 0
    assert "No approved report is published yet." in (out / "index.html").read_text()
    assert json.loads((out / "api/v1/index.json").read_text())["markets"] == []
    assert (out / "api/v1/schema/market-report.schema.json").exists()


def test_every_file_stored_under_reports_is_a_report_whose_pointers_resolve():
    from riskdesk.report import resolve
    from riskdesk.site import load_reports

    stored = sorted((REPO / "reports").rglob("*.json"))
    assert stored, "the repository stores at least one report"
    published, skipped = load_reports(REPO / "reports")  # raises on a file that is not one
    assert len(published) + len(skipped) == len(stored)
    for path in stored:
        document = json.loads(path.read_text())
        assert path.parts[-3:] == (
            str(document["chain_id"]),
            document["market_id"],
            f"{document['block']}.json",
        )
        for item in document["findings"] + document["unevaluated"]:
            for pointer in item["evidence"]:
                resolve(document, pointer)


def test_the_age_comes_from_the_block_time_in_the_report_and_old_reports_are_marked(tmp_path):
    reports = tmp_path / "reports"
    report = _report(tmp_path, IDS[0])
    _write(reports, "a", report)
    mined = block_time(report)
    assert mined is not None and mined.timestamp() == report.documents.supply.block_timestamp

    soon = mined + timedelta(hours=30)
    build_site(reports, tmp_path / "soon", soon)
    page = (tmp_path / "soon" / f"markets/1-{IDS[0]}/index.html").read_text()
    assert f"Block time</dt><dd>{mined:%Y-%m-%d %H:%M} UTC" in page.replace("\n", "")
    assert "30 hours" in page and "30 hours" in (tmp_path / "soon/index.html").read_text()
    index = json.loads((tmp_path / "soon/api/v1/index.json").read_text())
    assert index["markets"][0]["block_time"] == mined.isoformat()

    build_site(reports, tmp_path / "late", mined + timedelta(days=STALE_DAYS, hours=1))
    late = (tmp_path / "late/index.html").read_text()
    assert f"{STALE_DAYS} days, older than {STALE_DAYS} days" in late


def test_a_report_with_no_block_time_says_so(tmp_path):
    report = _report(tmp_path, IDS[0], approved=False)
    bare = report.documents.model_copy(update={"supply": None, "histories": {}})
    assert block_time(report.model_copy(update={"documents": bare})) is None
