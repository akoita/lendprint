"""Settings from the environment. Nothing here has a silent fallback to fake data."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    rpc_url: str | None
    db_path: Path
    outbox_path: Path | None
    webhook_url: str | None
    rpc_urls: dict[int, str] = field(default_factory=dict)
    #: Overrides the Morpho API base URL used for discovery (``RISKDESK_MORPHO_API``).
    morpho_api_url: str | None = None
    #: Seconds between two requests of a reading command (``RISKDESK_RPC_PACE``): a metered
    #: node refuses a burst.
    rpc_pace: float = 0.0
    #: The model provider key for the analyst (``RISKDESK_MODEL_API_KEY``, else
    #: ``OPENAI_API_KEY``). Only ``explain`` and ``eval-analyst`` use it.
    model_api_key: str | None = None
    #: ``RISKDESK_ANALYST_MODEL``.
    analyst_model: str = "gpt-6.1-terra"
    #: ``RISKDESK_GRADER_MODEL``: the second model that grades clarity in the eval.
    grader_model: str = "gpt-6.2-sol"
    #: ``RISKDESK_AUDIT_LOG``: one JSON line per model call.
    audit_path: Path = Path(".riskdesk/audit.jsonl")

    @property
    def secrets(self) -> tuple[str, ...]:
        """Values that must never appear in a prompt or a model's answer."""
        urls = [self.rpc_url, self.webhook_url, *self.rpc_urls.values()]
        return tuple(value for value in (self.model_api_key, *urls) if value)

    def rpc_for(self, chain_id: int) -> str | None:
        """``RISKDESK_RPC_URL_<chain id>`` if set, else ``RISKDESK_RPC_URL``."""
        return self.rpc_urls.get(chain_id) or self.rpc_url

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ if env is None else env)
        outbox = env.get("RISKDESK_OUTBOX")
        return cls(
            rpc_url=env.get("RISKDESK_RPC_URL") or None,
            db_path=Path(env.get("RISKDESK_DB", ".riskdesk/riskdesk.sqlite3")),
            outbox_path=Path(outbox) if outbox else None,
            webhook_url=env.get("RISKDESK_WEBHOOK_URL") or None,
            morpho_api_url=env.get("RISKDESK_MORPHO_API") or None,
            rpc_pace=float(env.get("RISKDESK_RPC_PACE") or 0),
            model_api_key=env.get("RISKDESK_MODEL_API_KEY") or env.get("OPENAI_API_KEY") or None,
            analyst_model=env.get("RISKDESK_ANALYST_MODEL") or "gpt-6.1-terra",
            grader_model=env.get("RISKDESK_GRADER_MODEL") or "gpt-6.2-sol",
            audit_path=Path(env.get("RISKDESK_AUDIT_LOG", ".riskdesk/audit.jsonl")),
            rpc_urls={
                int(name.removeprefix("RISKDESK_RPC_URL_")): url
                for name, url in env.items()
                if name.startswith("RISKDESK_RPC_URL_")
                and name.removeprefix("RISKDESK_RPC_URL_").isdigit()
                and url
            },
        )
