import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import httpx
import pytest

from riskdesk.adapters.notifiers import OutboxNotifier, WebhookNotifier
from riskdesk.adapters.sqlite_store import SqliteFindingStore
from riskdesk.domain.models import Evidence, Finding, Severity

pytestmark = pytest.mark.unit

FINDING = Finding(
    rule="feed.stale",
    severity=Severity.HIGH,
    subject="0xfeed",
    message="old",
    evidence=(Evidence(address="0xfeed", call="latestRoundData()", value="answer=1", block=12),),
    observed_at=datetime(2026, 11, 30, tzinfo=UTC),
)


def test_store_round_trips_a_finding(tmp_path):
    store = SqliteFindingStore(tmp_path / "db" / "f.sqlite3")
    assert store.add(FINDING) == 1
    assert store.recent() == [FINDING]
    store.close()


def test_store_lists_newest_first(tmp_path):
    store = SqliteFindingStore(tmp_path / "f.sqlite3")
    store.add(FINDING)
    store.add(Finding("feed.non_positive", Severity.CRITICAL, "0xfeed", "zero"))
    assert [f.rule for f in store.recent()] == ["feed.non_positive", "feed.stale"]
    assert [f.rule for f in store.recent(limit=1)] == ["feed.non_positive"]


def test_outbox_appends_one_json_line_per_finding(tmp_path):
    outbox = tmp_path / "out" / "outbox.jsonl"
    assert OutboxNotifier(outbox).send([FINDING, FINDING]) == 2
    lines = [json.loads(line) for line in outbox.read_text().splitlines()]
    assert len(lines) == 2
    assert lines[0]["rule"] == "feed.stale"
    assert lines[0]["evidence"][0]["call"] == "latestRoundData()"


class _Recorder(BaseHTTPRequestHandler):
    bodies: ClassVar[list] = []
    status = 204

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        type(self).bodies.append(json.loads(self.rfile.read(length)))
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def webhook_server():
    _Recorder.bodies = []
    _Recorder.status = 204
    server = HTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/hook", _Recorder
    server.shutdown()
    server.server_close()


def test_webhook_posts_the_batch(webhook_server):
    url, recorder = webhook_server
    assert WebhookNotifier(url).send([FINDING]) == 1
    assert recorder.bodies[0]["findings"][0]["subject"] == "0xfeed"


def test_webhook_sends_nothing_for_no_findings(webhook_server):
    url, recorder = webhook_server
    assert WebhookNotifier(url).send([]) == 0
    assert recorder.bodies == []


def test_webhook_raises_on_an_error_status(webhook_server):
    url, recorder = webhook_server
    recorder.status = 500
    with pytest.raises(httpx.HTTPStatusError):
        WebhookNotifier(url).send([FINDING])
