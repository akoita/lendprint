"""The OpenAI Responses API as a model provider. No tool is ever offered to the model."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx

from riskdesk.analyst.port import ModelError, ModelRequest, ModelResponse

URL = "https://api.openai.com/v1/responses"
#: USD per million tokens (input, output), standard tier, short context, as listed on
#: the provider's pricing page on 2026-12-20. A model not listed here has no cost figure.
PRICES: dict[str, tuple[str, str]] = {
    "gpt-6.3-astra": ("8.00", "40.00"),
    "gpt-6.2-sol": ("2.00", "10.00"),
    "gpt-6.1-terra": ("1.00", "5.00"),
    "gpt-6-luna": ("0.10", "0.50"),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> str | None:
    price = PRICES.get(model)
    if price is None:
        return None
    total = (Decimal(price[0]) * input_tokens + Decimal(price[1]) * output_tokens) / 1_000_000
    return str(total.quantize(Decimal("0.000001")))


class OpenAIResponses:
    name = "openai"

    def __init__(self, api_key: str, client: httpx.Client | None = None, timeout: float = 300.0):
        self._key = api_key
        self._client = client or httpx.Client(timeout=timeout)

    def complete(self, request: ModelRequest) -> ModelResponse:
        body: dict[str, Any] = {
            "model": request.model,
            "instructions": request.instructions,
            "input": request.input,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": request.schema_name,
                    "strict": True,
                    "schema": request.schema,
                }
            },
            **request.parameters,
        }
        try:
            response = self._client.post(
                URL, json=body, headers={"Authorization": f"Bearer {self._key}"}
            )
        except httpx.HTTPError as exc:
            raise ModelError(f"{type(exc).__name__} from the model provider") from None
        try:
            payload = response.json()
        except ValueError:
            raise ModelError(f"HTTP {response.status_code}: not JSON") from None
        if response.status_code >= 400 or payload.get("error"):
            error = payload.get("error") or {}
            detail = error.get("code") or error.get("type") or "error"
            raise ModelError(f"HTTP {response.status_code} from the model provider: {detail}")
        if payload.get("status") != "completed":
            reason = (payload.get("incomplete_details") or {}).get("reason", "unknown")
            raise ModelError(f"the model did not finish: {payload.get('status')} ({reason})")
        text, tools = "", []
        for output in payload.get("output", []):
            if output.get("type") == "message":
                text += "".join(
                    part.get("text", "")
                    for part in output.get("content", [])
                    if part.get("type") == "output_text"
                )
            elif output.get("type") != "reasoning":
                tools.append(str(output.get("name") or output.get("type")))
        usage = payload.get("usage") or {}
        tokens_in, tokens_out = int(usage.get("input_tokens", 0)), int(
            usage.get("output_tokens", 0)
        )
        model = str(payload.get("model", request.model))
        return ModelResponse(
            text=text,
            model=model,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            tool_calls=tuple(tools),
            cost_usd=cost_usd(model, tokens_in, tokens_out),
        )
