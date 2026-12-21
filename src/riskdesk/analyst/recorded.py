"""Record a provider's answers, and answer from a recording: for the eval and its tests.

A recording holds, per request, the answer the real model gave. Replaying it repeats a
run byte for byte with no network and no key, and fails loudly on a request it does not
hold, which is what happens when the prompt, the masking or a case changes.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from riskdesk.analyst.port import ModelError, ModelProvider, ModelRequest, ModelResponse
from riskdesk.analyst.runtime import sha256


def request_key(request: ModelRequest) -> str:
    shape = [request.model, request.instructions, request.input, request.schema, request.parameters]
    return sha256(json.dumps(shape, sort_keys=True))


class RecordingProvider:
    def __init__(self, inner: ModelProvider) -> None:
        self._inner = inner
        self.name = inner.name
        self.entries: list[dict[str, Any]] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        response = self._inner.complete(request)
        entry = {"request": request_key(request), "response": asdict(response)}
        self.entries.append(entry)
        return response

    def save(self, path: Path, **meta: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        document = {**meta, "provider": self.name, "answers": self.entries}
        path.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n")


class ReplayProvider:
    """Answers from a recording, each recorded answer once, in the order recorded."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.name = str(document["provider"])
        self._answers: dict[str, list[dict[str, Any]]] = {}
        for entry in document["answers"]:
            self._answers.setdefault(entry["request"], []).append(entry["response"])

    @classmethod
    def load(cls, path: Path) -> ReplayProvider:
        return cls(json.loads(path.read_text()))

    def complete(self, request: ModelRequest) -> ModelResponse:
        answers = self._answers.get(request_key(request))
        if not answers:
            raise ModelError(
                "the recording holds no answer for this request: the prompt, the masking "
                "or the case changed since it was recorded"
            )
        answer = answers.pop(0)
        return ModelResponse(**{**answer, "tool_calls": tuple(answer["tool_calls"])})
