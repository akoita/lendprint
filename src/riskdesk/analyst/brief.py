"""What the analyst is given, and what it must return.

``PROMPT_VERSION`` changes with any edit to the instructions, the input layout or the
output schema. The eval results stored in the repository name the prompt they measured,
and a test fails when they no longer match this file.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from riskdesk.explanation import MAX_STATEMENT, MAX_STATEMENTS, items

PROMPT_VERSION = "1"

INSTRUCTIONS = f"""\
You explain an automated risk report about one lending market to a risk analyst.

The report was produced by deterministic checks of public chain state at one block. You
receive its items as JSON. Each item has an id: a JSON Pointer such as /findings/0,
/unevaluated/2, /stress/1 or /severity. The findings and their severities are final. You
explain them. You do not add, remove, merge or re-grade findings.

Rules, checked by a program after you answer. An answer that breaks one is discarded.
1. Every statement cites the ids of the items it rests on, in "cites".
2. Use a number only if it appears, written the same way, in an item you cite. Do not
   compute, round, convert or estimate numbers. Count words ("two", "several") are fine.
3. Write an address only if it appears in an item you cite, in full.
4. Tokens like «T3» stand for text read from the chain that you cannot see. You may use
   a token that appears in an item you cite, exactly as written. Never guess what it means.
5. Explain every finding exactly once in "findings", the most important first. Each
   entry cites its own finding id.
6. Do not state a severity that differs from the item's. Do not give advice to buy,
   sell, lend or borrow. No links.
7. A rule listed under /unevaluated could not be decided. Say what is unknown; never
   treat it as safe.
8. If there is no finding, say so plainly in the summary and say what was not evaluated.

Write for a busy professional: plain words, short sentences, no filler, no hedging
beyond what the items say. Each statement is at most {MAX_STATEMENT} characters; each list
has at most {MAX_STATEMENTS} statements.

- "summary": what matters most about this market, in two to four statements.
- "findings": for each finding, why it matters and what it allows or prevents.
- "what_would_change": observable facts that would make a finding go away or get worse.
- "open_questions": what the report does not establish and a reviewer should look at.
"""

_STATEMENT = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "cites": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["text", "cites"],
    "additionalProperties": False,
}
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "array", "items": _STATEMENT},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding": {"type": "integer"},
                    "text": {"type": "string"},
                    "cites": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["finding", "text", "cites"],
                "additionalProperties": False,
            },
        },
        "what_would_change": {"type": "array", "items": _STATEMENT},
        "open_questions": {"type": "array", "items": _STATEMENT},
    },
    "required": ["summary", "findings", "what_would_change", "open_questions"],
    "additionalProperties": False,
}


def prompt_sha256() -> str:
    """A hash of everything that shapes the model's behaviour besides the report."""
    shape = json.dumps([PROMPT_VERSION, INSTRUCTIONS, OUTPUT_SCHEMA], sort_keys=True)
    return hashlib.sha256(shape.encode()).hexdigest()


def model_input(report: dict[str, Any]) -> str:
    """The items of ``report`` as the model sees them: masked, and nothing else."""
    listed = [{"id": pointer, "item": item} for pointer, item in items(report).items()]
    return json.dumps({"items": listed}, ensure_ascii=False, sort_keys=True, indent=1)
