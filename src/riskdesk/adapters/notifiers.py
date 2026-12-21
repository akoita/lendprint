"""``Notifier`` port: a JSON-lines outbox file, and a webhook."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

import httpx

from riskdesk.domain.models import Finding


def to_json(finding: Finding) -> dict:
    return {
        "rule": finding.rule,
        "severity": finding.severity.value,
        "subject": finding.subject,
        "message": finding.message,
        "evidence": [e.__dict__ for e in finding.evidence],
        "observed_at": finding.observed_at.isoformat() if finding.observed_at else None,
    }


class OutboxNotifier:
    """Appends one JSON object per finding to a file. Tests read this file."""

    def __init__(self, path: str | Path):
        self._path = Path(path)

    def send(self, findings: Iterable[Finding]) -> int:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        sent = 0
        with self._path.open("a", encoding="utf-8") as out:
            for finding in findings:
                out.write(json.dumps(to_json(finding)) + "\n")
                sent += 1
        return sent


class WebhookNotifier:
    """POSTs ``{"findings": [...]}`` to a URL. A non-2xx answer raises."""

    def __init__(self, url: str, client: httpx.Client | None = None, timeout: float = 10.0):
        self._url = url
        self._client = client or httpx.Client(timeout=timeout)

    def send(self, findings: Iterable[Finding]) -> int:
        batch = [to_json(f) for f in findings]
        if not batch:
            return 0
        self._client.post(self._url, json={"findings": batch}).raise_for_status()
        return len(batch)
