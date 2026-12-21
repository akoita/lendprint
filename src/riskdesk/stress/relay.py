"""A local JSON-RPC relay between Anvil and the chain: read-only, cached, replayable.

Anvil forks from this relay, never from the archive endpoint itself. That gives three
things. The relay forwards read methods only, so nothing Anvil does can reach the real
network as a transaction. It answers a repeated request from memory, so a second fork of
the same block costs nothing. And it can answer from a recording, so a run repeats in CI
with no network.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from riskdesk.adapters.evm import Rpc
from riskdesk.adapters.jsonrpc import CallReverted, RpcError, _key

#: The only methods the relay forwards. Every one reads.
READ_METHODS = frozenset(
    {
        "eth_blockNumber",
        "eth_call",
        "eth_chainId",
        "eth_feeHistory",
        "eth_gasPrice",
        "eth_getBalance",
        "eth_getBlockByHash",
        "eth_getBlockByNumber",
        "eth_getCode",
        "eth_getLogs",
        "eth_getStorageAt",
        "eth_getTransactionCount",
        "eth_maxPriorityFeePerGas",
    }
)
#: Lookups of a transaction. The fork asks upstream for one it does not hold yet; a
#: transaction made on the fork is never on the real chain, so the relay answers null.
ABSENT_METHODS = frozenset({"eth_getTransactionByHash", "eth_getTransactionReceipt"})
#: Methods Anvil tries first and does without. Refusing them is not a lost answer.
OPTIONAL_METHODS = frozenset({"eth_getAccountInfo"})


class Relay:
    """Serves ``upstream`` on ``http://127.0.0.1:<port>``. Use as a context manager."""

    def __init__(self, upstream: Rpc):
        self._upstream = upstream
        self._lock = threading.Lock()
        self._cache: dict[str, dict[str, Any]] = {}
        #: Requests sent upstream, and requests refused or failed, by method.
        self.forwarded = 0
        self.refused: dict[str, int] = {}
        self.failed: dict[str, int] = {}
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                try:
                    body = json.loads(self.rfile.read(length))
                except ValueError:
                    self.send_error(400)
                    return
                answer = (
                    [relay.answer(item) for item in body]
                    if isinstance(body, list)
                    else relay.answer(body)
                )
                data = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    return  # the fork was stopped while it waited for this answer

            def log_message(self, format: str, *args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> Relay:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def answer(self, request: object) -> dict[str, Any]:
        """The JSON-RPC answer to one request object."""
        if not isinstance(request, dict) or not isinstance(request.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "bad"}}
        method, params, ident = request["method"], request.get("params") or [], request.get("id")
        if method in ABSENT_METHODS:
            return {"jsonrpc": "2.0", "id": ident, "result": None}
        if method not in READ_METHODS:
            with self._lock:
                self.refused[method] = self.refused.get(method, 0) + 1
            error = {"code": -32601, "message": f"the relay does not forward {method}"}
            return {"jsonrpc": "2.0", "id": ident, "error": error}
        key = _key(method, params)
        with self._lock:
            body = self._cache.get(key)
            if body is None:
                self.forwarded += 1
                try:
                    body = {"result": self._upstream.call(method, params)}
                except CallReverted as exc:
                    body = {"error": {"code": 3, "message": str(exc)}}
                except RpcError as exc:
                    self.failed[method] = self.failed.get(method, 0) + 1
                    return {
                        "jsonrpc": "2.0",
                        "id": ident,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                self._cache[key] = body
        return {"jsonrpc": "2.0", "id": ident, **body}

    def lost(self) -> dict[str, int]:
        """Requests that got no answer and that a run cannot do without, by method."""
        counts = dict(self.failed)
        for method, count in self.refused.items():
            if method not in OPTIONAL_METHODS:
                counts[method] = counts.get(method, 0) + count
        return counts
