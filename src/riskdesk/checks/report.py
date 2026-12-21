"""The shape of a check's result: findings, and the rules that could not be evaluated."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Severity = Literal["info", "low", "medium", "high", "critical"]
SEVERITIES: tuple[str, ...] = ("info", "low", "medium", "high", "critical")  # ascending


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Rule(_Model):
    """A catalogue entry. ``id`` never changes once published; ``template`` uses ``{name}``."""

    id: str
    severity: Severity
    title: str
    template: str


class Finding(_Model):
    """One rule that fired. ``evidence`` holds JSON Pointers into the checked document."""

    rule: str
    severity: Severity
    subject: str
    explanation: str
    values: dict[str, str]
    evidence: list[str]


class Unevaluated(_Model):
    """A rule that applies but could not be decided from the document, and why."""

    rule: str
    reason: str
    evidence: list[str]


def fire(rule: Rule, subject: str, evidence: list[str], **values: object) -> Finding:
    shown = {k: str(v) for k, v in values.items()}
    return Finding(
        rule=rule.id,
        severity=rule.severity,
        subject=subject,
        explanation=rule.template.format(**shown),
        values=shown,
        evidence=evidence,
    )
