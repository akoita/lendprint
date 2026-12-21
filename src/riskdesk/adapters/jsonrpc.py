"""JSON-RPC transport: the live client, and a recorder and a replayer for snapshot tests.

A snapshot is the exact list of requests a read made at one block and what the node
answered. Replaying it gives the same output byte for byte, with no network, and fails
loudly on any request the recording does not hold.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from itertools import count
from pathlib import Path
from urllib.parse import urlsplit

import httpx


class RpcError(RuntimeError):
    """The node was unreachable, answered with an error, or with something that is not a result."""


class CallReverted(RpcError):
    """The node executed an ``eth_call`` and it reverted: the function is absent or refused."""


class WriteRefused(RpcError):
    """The method is not a read, and this client reads only. Nothing was sent."""


#: Every method a client may send to a real network. Each one reads. Anything else,
#: ``eth_sendRawTransaction`` and ``eth_sendTransaction`` included, is refused before a
#: byte leaves the process.
READ_ONLY_METHODS = frozenset(
    {
        "eth_blockNumber",
        "eth_call",
        "eth_chainId",
        "eth_feeHistory",
        "eth_gasPrice",
        "eth_getAccountInfo",
        "eth_getBalance",
        "eth_getBlockByHash",
        "eth_getBlockByNumber",
        "eth_getCode",
        "eth_getLogs",
        "eth_getStorageAt",
        "eth_getTransactionByHash",
        "eth_getTransactionCount",
        "eth_getTransactionReceipt",
        "eth_maxPriorityFeePerGas",
    }
)
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def raise_for_error(method: str, error: object) -> None:
    message = str(error.get("message", "")) if isinstance(error, dict) else str(error)
    if method == "eth_call" and "revert" in message.lower():
        raise CallReverted(f"{method}: {message}")
    raise RpcError(f"{method}: {error}")


#: Seconds to wait before retrying a request the node answered with HTTP 429.
BATCH_BACKOFF = (1.0, 3.0, 9.0)


#: JSON-RPC error codes nodes use for "too many requests".
RATE_LIMIT_CODES = (429, -32005)
#: How many requests of a batch are sent again in one request after a rate limit.
RETRY_BATCH = 2


def _rate_limited(answer: object) -> bool:
    error = answer.get("error") if isinstance(answer, dict) else None
    return isinstance(error, dict) and error.get("code") in RATE_LIMIT_CODES


def endpoint_name(url: str) -> str:
    """Scheme and host of ``url``. Providers put the access key in the path or the query,
    so an error message names the endpoint this way and never prints the URL."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname or '?'}"


class JsonRpc:
    """A minimal JSON-RPC client. One instance per endpoint."""

    def __init__(
        self,
        url: str,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
        sleep: Callable[[float], None] = time.sleep,
        min_interval: float = 0.0,
        backoff: tuple[float, ...] = BATCH_BACKOFF,
        clock: Callable[[], float] = time.monotonic,
        local_fork: bool = False,
    ):
        if local_fork and urlsplit(url).hostname not in _LOOPBACK:
            raise ValueError(
                f"{endpoint_name(url)} is not this machine: only a local fork takes writes"
            )
        #: A fork on this machine (Anvil) takes every method: its transactions exist
        #: nowhere else. Any other endpoint takes ``READ_ONLY_METHODS`` only.
        self._local_fork = local_fork
        self._url = url
        self._client = client or httpx.Client(timeout=timeout)
        self._ids = count(1)
        self._sleep = sleep
        self._name = endpoint_name(url)
        #: Seconds between two HTTP requests. Metered endpoints limit requests per second,
        #: whatever a batch holds, so a long read paces itself instead of being refused.
        self._min_interval = min_interval
        self._backoff = backoff
        self._clock = clock
        self._last_post: float | None = None

    def _pace(self) -> None:
        now = self._clock()
        if self._min_interval and self._last_post is not None:
            wait = self._last_post + self._min_interval - now
            if wait > 0:
                self._sleep(wait)
                now += wait
        self._last_post = now

    def _post(self, body: object, what: str) -> object:
        """The decoded answer to ``body``. A 429 is retried after each wait in
        ``backoff``: public and metered nodes rate-limit bursts."""
        try:
            for wait in (*self._backoff, None):
                self._pace()
                response = self._client.post(self._url, json=body)
                if response.status_code != 429 or wait is None:
                    break
                self._sleep(wait)
        except httpx.HTTPError as exc:
            raise RpcError(f"{what}: {type(exc).__name__} from {self._name}") from None
        if response.status_code >= 400:
            raise RpcError(f"{what}: HTTP {response.status_code} from {self._name}")
        try:
            return response.json()
        except ValueError:
            raise RpcError(f"{what}: {self._name} did not answer JSON") from None

    def _refuse_writes(self, methods: Iterable[str]) -> None:
        if self._local_fork:
            return
        for method in methods:
            if method not in READ_ONLY_METHODS:
                raise WriteRefused(
                    f"{method}: refused, this client only reads; nothing was sent to {self._name}"
                )

    def call(self, method: str, params: list) -> object:
        self._refuse_writes([method])
        body = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
        payload = self._post(body, method)
        if not isinstance(payload, dict):
            raise RpcError(f"{method}: the node did not answer an object: {payload!r}")
        if "error" in payload:
            raise_for_error(method, payload["error"])
        if "result" not in payload:
            raise RpcError(f"{method}: no result in {payload!r}")
        return payload["result"]

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        """Send ``calls`` as one JSON-RPC batch. Each answer is the result, or the
        ``RpcError`` that request alone would have raised; a failed batch raises."""
        if not calls:
            return []
        self._refuse_writes(method for method, _ in calls)
        ids = [next(self._ids) for _ in calls]
        body = [
            {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
            for i, (method, params) in zip(ids, calls, strict=True)
        ]
        by_id: dict[object, dict] = {}
        # A metered node sometimes answers part of a batch and rate-limits the rest: the
        # requests without an answer are sent again after each wait in ``backoff``. They
        # go a few per request, because such a node budgets by the work a request holds
        # and refuses a large batch again however long the wait was.
        pieces = [body]
        for wait in (*self._backoff, None):
            for piece in pieces:
                payload = self._post(piece, f"batch of {len(calls)}")
                if not isinstance(payload, list):
                    if wait is None or not _rate_limited(payload):
                        raise RpcError(
                            f"batch of {len(calls)}: the node did not answer a list: {payload!r}"
                        )
                    payload = []
                for item in payload:
                    if isinstance(item, dict) and not _rate_limited(item):
                        by_id[item.get("id")] = item
            body = [request for request in body if request["id"] not in by_id]
            if not body or wait is None:
                break
            pieces = [body[i : i + RETRY_BATCH] for i in range(0, len(body), RETRY_BATCH)]
            self._sleep(wait)
        answers: list[object] = []
        for i, (method, _params) in zip(ids, calls, strict=True):
            item = by_id.get(i)
            if item is None:
                raise RpcError(f"batch of {len(calls)}: no answer for request {i} ({method})")
            if "error" in item:
                try:
                    raise_for_error(method, item["error"])
                except RpcError as exc:
                    answers.append(exc)
            elif "result" not in item:
                answers.append(RpcError(f"{method}: no result in {item!r}"))
            else:
                answers.append(item["result"])
        return answers

    def eth_call(self, to: str, data: str, block: str = "latest") -> bytes:
        result = self.call("eth_call", [{"to": to, "data": data}, block])
        if not isinstance(result, str) or not result.startswith("0x"):
            raise RpcError(f"eth_call to {to}: unexpected result {result!r}")
        return bytes.fromhex(result[2:])


def _key(method: str, params: list) -> str:
    return json.dumps([method, params], sort_keys=True, separators=(",", ":"))


class RecordingRpc:
    """Wraps a live client and keeps every request and answer, reverts included."""

    def __init__(self, inner: JsonRpc | ReplayRpc | RecordingRpc):
        self._inner = inner
        self.entries: list[dict[str, object]] = []
        self._seen: set[str] = set()

    def call(self, method: str, params: list) -> object:
        key = _key(method, params)
        try:
            result = self._inner.call(method, params)
        except CallReverted as exc:
            if key not in self._seen:
                self._seen.add(key)
                self.entries.append({"method": method, "params": params, "revert": str(exc)})
            raise
        if key not in self._seen:
            self._seen.add(key)
            self.entries.append({"method": method, "params": params, "result": result})
        return result

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        answers = self._inner.batch(calls)
        for (method, params), answer in zip(calls, answers, strict=True):
            key = _key(method, params)
            if key in self._seen or (
                isinstance(answer, RpcError) and not isinstance(answer, CallReverted)
            ):
                continue
            self._seen.add(key)
            entry: dict[str, object] = {"method": method, "params": params}
            entry.update(
                {"revert": str(answer)} if isinstance(answer, CallReverted) else {"result": answer}
            )
            self.entries.append(entry)
        return answers

    def save(self, path: Path, **meta: object) -> None:
        """Write the recording, with ``meta`` (chain id, block, what was read) beside it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        document = {**meta, "requests": self.entries}
        path.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n")


class ReplayRpc:
    """Answers from a recording. A request the recording does not hold is an error."""

    def __init__(self, entries: list[dict[str, object]]):
        self._answers: dict[str, dict[str, object]] = {}
        for entry in entries:
            method, params = str(entry["method"]), entry["params"]
            assert isinstance(params, list)
            self._answers[_key(method, params)] = entry

    @classmethod
    def load(cls, path: Path) -> ReplayRpc:
        return cls(json.loads(path.read_text())["requests"])

    def call(self, method: str, params: list) -> object:
        entry = self._answers.get(_key(method, params))
        if entry is None:
            raise RpcError(f"{method} {params!r} is not in the recording")
        if "revert" in entry:
            raise CallReverted(str(entry["revert"]))
        return entry["result"]

    def batch(self, calls: list[tuple[str, list]]) -> list[object]:
        answers: list[object] = []
        for method, params in calls:
            try:
                answers.append(self.call(method, params))
            except CallReverted as exc:
                answers.append(exc)
        return answers
