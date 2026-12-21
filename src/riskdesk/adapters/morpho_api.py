"""Candidate markets and vaults from the Morpho REST API.

Discovery only: it answers *which* markets could be read. The API returns addresses and
identifiers with no sizes, so ranking happens on chain (``morpho_discovery``), and every
number in a report comes from the chain, never from this API.

Only *listed* markets are candidates: anyone can create a Morpho market, and an unlisted one
can be built to look large. The vault endpoint has no such filter; it returns the vaults
Morpho indexes.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import httpx

from riskdesk.adapters.jsonrpc import RpcError

MORPHO_API = "https://blue-api.morpho.org/v0"
PAGE_SIZE = 1000  # the API's maximum
MAX_PAGES = 50


@dataclass(frozen=True)
class MarketCandidate:
    market_id: str
    loan_token: str


@dataclass(frozen=True)
class VaultCandidate:
    address: str
    asset: str


class MorphoApi:
    def __init__(self, url: str = MORPHO_API, client: httpx.Client | None = None):
        self._url = url.rstrip("/")
        self._client = client or httpx.Client(timeout=30)

    def _rows(self, path: str, params: dict[str, str]) -> Iterator[dict]:
        """Every row of a cursor-paginated list. A malformed answer is an error, not an
        empty list: a silent empty discovery would read as "no markets"."""
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            query = {**params, "limit": str(PAGE_SIZE)}
            if cursor:
                query["cursor"] = cursor
            try:
                response = self._client.get(f"{self._url}{path}", params=query)
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise RpcError(f"Morpho API {path}: {exc}") from exc
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise RpcError(f"Morpho API {path}: no data list in the answer")
            yield from rows
            cursor = payload.get("cursor")
            if not cursor or not rows:
                return
        raise RpcError(f"Morpho API {path}: more than {MAX_PAGES} pages")

    @staticmethod
    def _on_chain(rows: Iterator[dict], chain_id: int, path: str, *keys: str) -> Iterator[dict]:
        """Rows of ``chain_id`` only. The API ignores query parameters it does not know, so a
        renamed filter would return every chain: filter again here."""
        for row in rows:
            if not isinstance(row, dict) or any(not row.get(key) for key in keys):
                raise RpcError(f"Morpho API {path}: a row lacks one of {', '.join(keys)}")
            if row.get("chain_id") == chain_id:
                yield row

    def listed_markets(self, chain_id: int) -> list[MarketCandidate]:
        path = "/blue/markets"
        rows = self._rows(path, {"chain_id": str(chain_id), "listed": "true"})
        return [
            MarketCandidate(str(row["market_id"]).lower(), str(row["loan_token"]).lower())
            for row in self._on_chain(rows, chain_id, path, "market_id", "loan_token")
        ]

    def vaults(self, chain_id: int) -> list[VaultCandidate]:
        """MetaMorpho (vault V1) vaults, then Vault V2 vaults."""
        candidates: list[VaultCandidate] = []
        for path in ("/vaults-v1", "/vaults-v2"):
            rows = self._rows(path, {"chain_ids": str(chain_id)})
            candidates += [
                VaultCandidate(str(row["vault_address"]).lower(), str(row["asset_address"]).lower())
                for row in self._on_chain(rows, chain_id, path, "vault_address", "asset_address")
            ]
        return candidates
