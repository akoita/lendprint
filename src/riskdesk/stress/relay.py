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
from typing import Any, Self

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
#: Methods Anvil 1.11 and later asks of the upstream node and forks without: the node's
#: own description and a block's access list (EIP-7928). Never forwarded, and not lost.
UNNEEDED_METHODS = frozenset({"anvil_nodeInfo", "eth_getBlockAccessList"})


#: Accounts the EVM itself calls when it mines a block: EIP-2935 block hashes, EIP-4788
#: beacon roots, EIP-7002 withdrawals and EIP-7251 consolidations. Anvil 1.11 and later
#: read them on every mined block; recordings made with earlier forks do not hold them.
SYSTEM_ACCOUNTS = frozenset(
    {
        "0x0000f90827f1c53a10cb7a02335b175320002935",
        "0x000f3df6d732807ef1319fb7b8bb8522d0beac02",
        "0x00000961ef480eb55e80d19ad83579a64c007002",
        "0x0000bbddc7ce488642fb579f8b00f3a590007251",
    }
)
#: What an account the recording never saw answers: no balance, no code, empty storage.
_EMPTY = {
    "eth_getBalance": "0x0",
    "eth_getTransactionCount": "0x0",
    "eth_getCode": "0x",
    "eth_getStorageAt": "0x" + "00" * 32,
}


class Relay:
    """Serves ``upstream`` on ``http://127.0.0.1:<port>``. Use as a context manager."""

    def __init__(self, upstream: Rpc):
        self._upstream = upstream
        self._lock = threading.Lock()
        self._cache: dict[str, dict[str, Any]] = {}
        #: Block hashes seen in block headers, to their number. Anvil 1.11 and later name
        #: the fork block by hash (EIP-1898); recordings name it by number.
        self._numbers: dict[str, str] = {}
        #: Requests sent upstream, and requests refused or failed, by method.
        self.forwarded = 0
        self.refused: dict[str, int] = {}
        #: Reads of a system account a recording did not hold, answered as empty.
        self.system_defaults = 0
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

    def __enter__(self) -> Self:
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
        with self._lock:
            params = [self._by_number(param) for param in params]
            key = _key(method, params)
            body = self._cache.get(key)
            if body is None:
                self.forwarded += 1
                try:
                    body = {"result": self._upstream.call(method, params)}
                except CallReverted as exc:
                    body = {"error": {"code": 3, "message": str(exc)}}
                except RpcError as exc:
                    if self._system_read(method, params, exc):
                        # Only a recording misses these. Morpho and the runner never read
                        # them, so the answer cannot change a result; it is counted.
                        self.system_defaults += 1
                        body = {"result": _EMPTY[method]}
                        self._cache[key] = body
                        return {"jsonrpc": "2.0", "id": ident, **body}
                    self.failed[method] = self.failed.get(method, 0) + 1
                    return {
                        "jsonrpc": "2.0",
                        "id": ident,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                self._cache[key] = body
            self._learn(body.get("result"))
        return {"jsonrpc": "2.0", "id": ident, **body}

    @staticmethod
    def _system_read(method: str, params: list, error: RpcError) -> bool:
        return (
            method in _EMPTY
            and bool(params)
            and str(params[0]).lower() in SYSTEM_ACCOUNTS
            and "not in the recording" in str(error)
        )

    def _learn(self, result: object) -> None:
        """Keep a block header's hash and number: a later request may name it by hash."""
        if isinstance(result, dict):
            block_hash, number = result.get("hash"), result.get("number")
            if isinstance(block_hash, str) and isinstance(number, str):
                self._numbers[block_hash.lower()] = number

    def _by_number(self, param: object) -> object:
        """``{"blockHash": h}`` as the block number, when the relay has seen block ``h``."""
        if isinstance(param, dict) and set(param) <= {"blockHash", "requireCanonical"}:
            number = self._numbers.get(str(param.get("blockHash", "")).lower())
            if number is not None:
                return number
        return param

    def lost(self) -> dict[str, int]:
        """Requests that got no answer and that a run cannot do without, by method."""
        counts = dict(self.failed)
        for method, count in self.refused.items():
            if method not in OPTIONAL_METHODS | UNNEEDED_METHODS:
                counts[method] = counts.get(method, 0) + count
        return counts
