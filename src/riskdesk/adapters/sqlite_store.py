"""``FindingStore`` on SQLite (standard library ``sqlite3``)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from riskdesk.domain.models import Evidence, Finding, Severity

SCHEMA = """
CREATE TABLE IF NOT EXISTS findings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    rule        TEXT NOT NULL,
    severity    TEXT NOT NULL,
    subject     TEXT NOT NULL,
    message     TEXT NOT NULL,
    evidence    TEXT NOT NULL,
    observed_at TEXT
)
"""


class SqliteFindingStore:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute(SCHEMA)
        self._db.commit()

    def add(self, finding: Finding) -> int:
        cursor = self._db.execute(
            "INSERT INTO findings (rule, severity, subject, message, evidence, observed_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                finding.rule,
                finding.severity.value,
                finding.subject,
                finding.message,
                json.dumps([e.__dict__ for e in finding.evidence]),
                finding.observed_at.isoformat() if finding.observed_at else None,
            ),
        )
        self._db.commit()
        return int(cursor.lastrowid or 0)

    def recent(self, limit: int = 50) -> list[Finding]:
        rows = self._db.execute(
            "SELECT rule, severity, subject, message, evidence, observed_at"
            " FROM findings ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            Finding(
                rule=rule,
                severity=Severity(severity),
                subject=subject,
                message=message,
                evidence=tuple(Evidence(**e) for e in json.loads(evidence)),
                observed_at=datetime.fromisoformat(observed) if observed else None,
            )
            for rule, severity, subject, message, evidence, observed in rows
        ]

    def close(self) -> None:
        self._db.close()
