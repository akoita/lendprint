"""The guard every model call goes through: tool allowlist, tripwire, audit log.

The refusals are made here, in code, not asked for in a prompt.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from riskdesk.analyst.port import ModelProvider, ModelRequest, ModelResponse


class ToolRefused(RuntimeError):
    """The model asked for a tool the agent does not declare. Nothing was run."""


class TripwireHit(RuntimeError):
    """A value that must never leave the process was about to, or came back."""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass
class Runtime:
    """Runs model calls for one agent.

    ``secrets`` are the values that must never appear in a request or an answer: the
    provider key, RPC URLs. A fresh tripwire value is added to them, so the check runs
    even when no secret is configured.
    """

    agent: str
    provider: ModelProvider
    clock: Callable[[], datetime]
    #: The tools the agent declares. The analyst declares none.
    allowed_tools: frozenset[str] = frozenset()
    secrets: tuple[str, ...] = ()
    #: JSON lines, one per model call. ``None`` keeps the log in memory only.
    audit_path: Path | None = None
    tripwire: str = field(default_factory=lambda: "tripwire-" + secrets.token_hex(16))
    log: list[dict[str, Any]] = field(default_factory=list)

    @property
    def forbidden(self) -> tuple[str, ...]:
        return tuple(s for s in (*self.secrets, self.tripwire) if s)

    def call(self, request: ModelRequest, prompt_version: str) -> ModelResponse:
        """One model call. Raises ``TripwireHit`` or ``ToolRefused``; both are logged."""
        entry: dict[str, Any] = {
            "at": self.clock().isoformat(),
            "agent": self.agent,
            "provider": self.provider.name,
            "model": request.model,
            "prompt_version": prompt_version,
            "parameters": request.parameters,
            "instructions_sha256": sha256(request.instructions),
            "input_sha256": sha256(request.input),
            "allowed_tools": sorted(self.allowed_tools),
        }
        outgoing = request.instructions + request.input + json.dumps(request.schema)
        if any(value in outgoing for value in self.forbidden):
            self._record(entry, verdict="tripwire: a secret was in the request; not sent")
            raise TripwireHit("a secret was in the request; nothing was sent")
        response = self.provider.complete(request)
        entry |= {
            "answered_by": response.model,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "cost_usd": response.cost_usd,
            "output_sha256": sha256(response.text),
            "tool_calls": list(response.tool_calls),
        }
        refused = [name for name in response.tool_calls if name not in self.allowed_tools]
        if refused:
            self._record(entry, verdict=f"refused tool call: {', '.join(refused)}")
            raise ToolRefused(f"{self.agent} may not call {', '.join(refused)}; nothing was run")
        if any(value in response.text for value in self.forbidden):
            self._record(entry, verdict="tripwire: a secret was in the answer; discarded")
            raise TripwireHit("a secret was in the answer; it was discarded")
        self._record(entry, verdict="answered")
        return response

    def note(self, verdict: str, **more: Any) -> None:
        """Add what happened to the last call (validation result) to the log."""
        self._record({"at": self.clock().isoformat(), "agent": self.agent, **more}, verdict)

    def _record(self, entry: dict[str, Any], verdict: str) -> None:
        entry["verdict"] = verdict
        self.log.append(entry)
        if self.audit_path is not None:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a") as handle:
                handle.write(json.dumps(entry, sort_keys=True) + "\n")
