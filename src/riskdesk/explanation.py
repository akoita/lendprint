"""The explanation a model may add to a market report, and the rules it must pass.

A model words the findings; it never produces one. Three things here make that hold:

* **Masking.** Text read from a chain (a token symbol, a feed description, a revert
  reason) never reaches the model. Each such string, and each of its words of three
  letters or more, is replaced by a token like ``«T3»`` wherever it appears in what the
  model is given. The model can refer to the token; rendering puts the text back.
* **Items.** The model is given a fixed list of items, each a part of the report at a
  JSON Pointer: the header, each finding, each rule that could not be evaluated, each
  stress result. It has nothing else to cite.
* **Validation.** Every statement must cite items, and every number, address and token
  in it must appear in an item it cites. ``problems`` lists what does not. A report with
  an explanation that has problems is not publishable.

Pure: standard library and pydantic, no network.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

#: Keys of the stored documents whose strings this project wrote. A string under any
#: other key was read from a chain, unless it is a number, hex or a time.
AUTHORED_KEYS = frozenset(
    {
        "kind",
        "status",
        "power",
        "protocol",
        "schema_version",
        "venue",
        "version",
        "call",
        "args",
        "rate_call",
        "via",
        "not_found",
        "note",
        "role",
        "reason",
    }
)
PLAIN = re.compile(r"0x[0-9a-fA-F]*|-?\d+(\.\d+)?|\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:\d\d)?")
TOKEN = re.compile(r"«T(\d+)»")
#: A chain word shorter than this is not masked on its own: "a", "of", "to".
WORD_LENGTH = 3
MAX_STATEMENT = 600
MAX_STATEMENTS = 8

_WORD = re.compile(r"[^\W_]+")
_HEX = re.compile(r"0x[0-9a-fA-F]+")
_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_SEVERITY = re.compile(r"\b(info|low|medium|high|critical)[\s-]+(?:severity|risk)\b", re.IGNORECASE)
_LINK = re.compile(r"https?://|www\.", re.IGNORECASE)
_HEADER = ("chain_id", "block", "market_id", "collateral", "loan", "severity")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Statement(_Model):
    """One or two sentences, and the report parts they rest on (JSON Pointers)."""

    text: str
    cites: list[str]


class FindingRationale(_Model):
    """Why one finding matters. ``finding`` is its index in the report."""

    finding: int
    text: str
    cites: list[str]


class ExplanationBody(_Model):
    summary: list[Statement]
    #: One per finding, the most important first.
    findings: list[FindingRationale]
    what_would_change: list[Statement]
    open_questions: list[Statement]


class Provenance(_Model):
    """What produced the explanation, enough to repeat or audit the run."""

    provider: str
    model: str
    prompt_version: str
    prompt_sha256: str
    parameters: dict[str, Any]
    input_sha256: str
    output_sha256: str
    input_tokens: int
    output_tokens: int
    #: Model calls made, the rejected ones included.
    attempts: int
    #: From the token counts and the price list in the provider adapter, or ``null``
    #: when the model has no listed price.
    cost_usd: str | None
    generated_at: datetime


class Explanation(_Model):
    """``body`` is what is published and may be edited by the reviewer. ``generated``
    is what the model returned, kept so the reviewer's edits can be shown."""

    body: ExplanationBody
    generated: ExplanationBody
    provenance: Provenance


class Edit(_Model):
    """One statement the reviewer changed, added (``before`` null) or removed."""

    path: str
    before: str | None
    after: str | None


# --------------------------------------------------------------------------- masking


def chain_strings(report: dict[str, Any]) -> frozenset[str]:
    """Every string in the report that was read from a chain."""
    found: set[str] = set()

    def walk(node: object, key: str) -> None:
        if isinstance(node, dict):
            for name, item in node.items():
                walk(item, name)
        elif isinstance(node, list):
            for item in node:
                walk(item, key)
        elif (
            isinstance(node, str)
            and node.strip()
            and key not in AUTHORED_KEYS
            and not PLAIN.fullmatch(node)
        ):
            found.add(node)

    walk(report["documents"], "")
    for key in ("collateral", "loan"):
        if isinstance(report.get(key), str) and report[key].strip():
            found.add(report[key])
    return frozenset(found)


class Mask:
    """Replaces chain text by tokens, and puts it back. Built from one report."""

    def __init__(self, strings: frozenset[str]) -> None:
        strings = frozenset(s for s in strings if s.strip() and not PLAIN.fullmatch(s))
        whole = sorted(strings, key=lambda s: (-len(s), s))
        words: dict[str, str] = {}
        for text in sorted(strings):
            for word in _WORD.findall(text):
                if len(word) >= WORD_LENGTH and not PLAIN.fullmatch(word):
                    words.setdefault(word.casefold(), word)
        taken = {text.casefold() for text in whole}
        parts = whole + [word for key, word in sorted(words.items()) if key not in taken]
        #: Token number -> the chain text it stands for.
        self.texts: dict[int, str] = dict(enumerate(parts, start=1))
        self._number = {text.casefold(): number for number, text in self.texts.items()}
        if parts:
            exact = "|".join(re.escape(text) for text in whole)
            loose = "|".join(re.escape(text) for text in parts[len(whole) :])
            pattern = "|".join(
                p for p in (exact, rf"(?<![^\W_])(?i:{loose})(?![^\W_])" if loose else "") if p
            )
            self._pattern: re.Pattern[str] | None = re.compile(pattern)
        else:
            self._pattern = None

    def mask(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda m: f"«T{self._number[m.group(0).casefold()]}»", text)

    def mask_all(self, node: Any) -> Any:
        """``node`` with every string value masked. Keys are this project's own."""
        if isinstance(node, dict):
            return {key: self.mask_all(value) for key, value in node.items()}
        if isinstance(node, list):
            return [self.mask_all(value) for value in node]
        return self.mask(node) if isinstance(node, str) else node

    def unmask(self, text: str) -> str:
        return TOKEN.sub(lambda m: self.texts.get(int(m.group(1)), m.group(0)), text)


# --------------------------------------------------------------------------- items


def _scalars(node: dict[str, Any]) -> dict[str, Any]:
    """The top of a stress result: scalars, and objects made of scalars."""
    kept: dict[str, Any] = {}
    for key, value in node.items():
        if isinstance(value, dict):
            inner = {k: v for k, v in value.items() if not isinstance(v, dict | list)}
            if inner:
                kept[key] = inner
        elif not isinstance(value, list):
            kept[key] = value
    return kept


def items(report: dict[str, Any]) -> dict[str, Any]:
    """What the model may cite: JSON Pointer -> that part of the report, masked.

    The same function builds the model's input and checks its output, so a statement is
    judged against exactly what the model was shown.
    """
    mask = Mask(chain_strings(report))
    found: dict[str, Any] = {f"/{key}": report.get(key) for key in _HEADER}
    for index, finding in enumerate(report["findings"]):
        found[f"/findings/{index}"] = {k: v for k, v in finding.items() if k != "evidence"}
    for index, rule in enumerate(report["unevaluated"]):
        found[f"/unevaluated/{index}"] = {k: v for k, v in rule.items() if k != "evidence"}
    for index, result in enumerate(report["stress"]):
        found[f"/stress/{index}"] = _scalars(result)
    return {pointer: mask.mask_all(item) for pointer, item in found.items()}


# --------------------------------------------------------------------------- validation


def _numbers(text: str) -> set[Decimal]:
    found = set()
    for token in _NUMBER.findall(_HEX.sub(" ", TOKEN.sub(" ", text))):
        try:
            found.add(Decimal(token.replace(",", "")).normalize())
        except InvalidOperation:
            continue
    return found


def _statement_problems(
    where: str, text: str, cites: list[str], available: dict[str, Any], need_cite: bool
) -> list[str]:
    found = []
    if not text.strip():
        found.append(f"{where}: empty")
    if len(text) > MAX_STATEMENT:
        found.append(f"{where}: longer than {MAX_STATEMENT} characters")
    if _LINK.search(text):
        found.append(f"{where}: contains a link")
    if need_cite and not cites:
        found.append(f"{where}: cites nothing")
    unknown = [cite for cite in cites if cite not in available]
    for cite in unknown:
        found.append(f"{where}: cites {cite}, which is not an item of this report")
    cited = json.dumps([available[cite] for cite in cites if cite in available], ensure_ascii=False)
    for number in sorted(_numbers(text) - _numbers(cited)):
        found.append(f"{where}: the number {number:f} is not in what it cites")
    known_hex = {value.lower() for value in _HEX.findall(cited)}
    for value in sorted({v.lower() for v in _HEX.findall(text)} - known_hex):
        found.append(f"{where}: {value} is not in what it cites")
    for token in sorted(set(TOKEN.findall(text)) - set(TOKEN.findall(cited)), key=int):
        found.append(f"{where}: «T{token}» is not in what it cites")
    severities = {
        str(available[cite].get("severity"))
        for cite in cites
        if isinstance(available.get(cite), dict)
    } | {str(available["/severity"])}
    for stated in _SEVERITY.findall(text):
        if stated.lower() not in severities:
            found.append(f"{where}: says {stated.lower()} severity, which no cited item has")
    return found


def problems(
    report: dict[str, Any], body: ExplanationBody, forbidden: tuple[str, ...] = ()
) -> list[str]:
    """Why ``body`` may not stand next to ``report``. Empty when it may.

    ``forbidden`` are strings that must not appear anywhere in the explanation: the
    runtime passes its secrets and its tripwire value.
    """
    available = items(report)
    found: list[str] = []
    count = len(report["findings"])
    explained = [rationale.finding for rationale in body.findings]
    if sorted(explained) != list(range(count)):
        found.append(
            f"findings: must explain each of the {count} findings exactly once, got {explained}"
        )
    if not body.summary:
        found.append("summary: empty")
    groups: list[tuple[str, list[Statement], bool]] = [
        ("summary", body.summary, True),
        ("what_would_change", body.what_would_change, True),
        ("open_questions", body.open_questions, False),
    ]
    for name, statements, need_cite in groups:
        if len(statements) > MAX_STATEMENTS:
            found.append(f"{name}: more than {MAX_STATEMENTS} statements")
        for index, statement in enumerate(statements):
            found += _statement_problems(
                f"{name}/{index}", statement.text, statement.cites, available, need_cite
            )
    for index, rationale in enumerate(body.findings):
        where = f"findings/{index}"
        own = f"/findings/{rationale.finding}"
        if own in available and own not in rationale.cites:
            found.append(f"{where}: does not cite the finding it explains ({own})")
        found += _statement_problems(where, rationale.text, rationale.cites, available, True)
    whole = body.model_dump_json()
    for secret in forbidden:
        if secret and secret in whole:
            found.append("the explanation contains a value that must never leave the process")
    return found


def edits(generated: ExplanationBody, body: ExplanationBody) -> list[Edit]:
    """What a reviewer changed between the model's output and the published body."""
    changed: list[Edit] = []
    for name in ("summary", "findings", "what_would_change", "open_questions"):
        before, after = getattr(generated, name), getattr(body, name)
        for index in range(max(len(before), len(after))):
            old = before[index].text if index < len(before) else None
            new = after[index].text if index < len(after) else None
            if old != new:
                changed.append(Edit(path=f"/{name}/{index}", before=old, after=new))
    return changed


class Rendered(_Model):
    """An explanation with chain text put back, for display. Escape before use."""

    summary: list[str] = Field(default_factory=list)
    #: (finding index, text), the most important first.
    findings: list[tuple[int, str]] = Field(default_factory=list)
    what_would_change: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


def render(report: dict[str, Any], body: ExplanationBody) -> Rendered:
    mask = Mask(chain_strings(report))
    return Rendered(
        summary=[mask.unmask(s.text) for s in body.summary],
        findings=[(r.finding, mask.unmask(r.text)) for r in body.findings],
        what_would_change=[mask.unmask(s.text) for s in body.what_would_change],
        open_questions=[mask.unmask(s.text) for s in body.open_questions],
    )
