"""The analyst: ask a model to word a report's findings, keep only what holds."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from riskdesk.analyst.brief import (
    INSTRUCTIONS,
    OUTPUT_SCHEMA,
    PROMPT_VERSION,
    model_input,
    prompt_sha256,
)
from riskdesk.analyst.port import ModelRequest
from riskdesk.analyst.runtime import Runtime, sha256
from riskdesk.explanation import Explanation, ExplanationBody, Provenance, problems

AGENT = "analyst"
#: Model calls per report: the first, and one more with the validator's objections.
ATTEMPTS = 2


@dataclass
class Outcome:
    """What one run produced. ``explanation`` is ``None`` when every attempt was rejected."""

    explanation: Explanation | None
    #: The validator's objections to each rejected attempt, in order.
    rejected: list[list[str]]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: str | None = None


def _parse(text: str) -> tuple[ExplanationBody | None, list[str]]:
    try:
        return ExplanationBody.model_validate(json.loads(text)), []
    except (ValueError, ValidationError) as exc:
        return None, [f"the answer is not the requested JSON: {type(exc).__name__}"]


def explain(
    report: dict[str, Any],
    runtime: Runtime,
    model: str,
    parameters: dict[str, Any] | None = None,
    attempts: int = ATTEMPTS,
) -> Outcome:
    """An explanation of ``report`` (its JSON form) that passes validation, or none.

    A rejected answer is asked for again once, with the objections. An answer that still
    does not hold is dropped: the report stays complete without an explanation.
    """
    parameters = parameters or {}
    base = model_input(report)
    outcome = Outcome(explanation=None, rejected=[])
    feedback = ""
    cost: Decimal | None = Decimal(0)
    for attempt in range(1, attempts + 1):
        request = ModelRequest(
            model=model,
            instructions=INSTRUCTIONS,
            input=base + feedback,
            schema=OUTPUT_SCHEMA,
            schema_name="explanation",
            parameters=parameters,
        )
        response = runtime.call(request, PROMPT_VERSION)
        outcome.input_tokens += response.input_tokens
        outcome.output_tokens += response.output_tokens
        cost = (
            None if cost is None or response.cost_usd is None else cost + Decimal(response.cost_usd)
        )
        outcome.cost_usd = None if cost is None else str(cost)
        body, found = _parse(response.text)
        if body is not None:
            found = problems(report, body, runtime.forbidden)
        if body is not None and not found:
            runtime.note("accepted", attempt=attempt, output_sha256=sha256(response.text))
            outcome.explanation = Explanation(
                body=body,
                generated=body,
                provenance=Provenance(
                    provider=runtime.provider.name,
                    model=response.model,
                    prompt_version=PROMPT_VERSION,
                    prompt_sha256=prompt_sha256(),
                    parameters=parameters,
                    input_sha256=sha256(base),
                    output_sha256=sha256(response.text),
                    input_tokens=outcome.input_tokens,
                    output_tokens=outcome.output_tokens,
                    attempts=attempt,
                    cost_usd=outcome.cost_usd,
                    generated_at=runtime.clock(),
                ),
            )
            return outcome
        runtime.note("rejected", attempt=attempt, problems=found)
        outcome.rejected.append(found)
        feedback = (
            "\n\nYour previous answer was discarded by the checking program for these "
            "reasons. Answer again and fix each one:\n" + "\n".join(f"- {p}" for p in found[:20])
        )
    return outcome
