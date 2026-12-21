"""The model provider port. The analyst talks to a model only through this."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ModelRequest:
    model: str
    instructions: str
    input: str
    #: JSON Schema the answer must fit.
    schema: dict[str, Any]
    schema_name: str
    max_output_tokens: int = 6000
    #: Provider parameters stored with the output (reasoning effort, ...).
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelResponse:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    #: Names of tools the model tried to call. The analyst declares none.
    tool_calls: tuple[str, ...] = ()
    #: USD for this call from the provider's listed prices, or ``None`` if not listed.
    cost_usd: str | None = None


class ModelError(RuntimeError):
    """The provider was unreachable or did not answer a usable response."""


class ModelProvider(Protocol):
    name: str

    def complete(self, request: ModelRequest) -> ModelResponse: ...
