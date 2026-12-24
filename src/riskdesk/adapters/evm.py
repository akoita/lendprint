"""Read-only EVM access at a pinned block: ABI words in, Python values and evidence out.

Only what the risk desk reads is supported: static ABI types, ``string``, ``address[]`` and
``bytes32`` results, and ``address``/``uint``/``bytes32``/``bytes4`` arguments, alone or in
a tuple. Every read returns a
``Read`` that keeps the raw bytes, so the caller can cite exactly what the chain said.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from Cryptodome.Hash import keccak

from riskdesk.adapters.jsonrpc import CallReverted, RpcError

BATCH_SIZE = 500  # requests per JSON-RPC batch
#: Blocks per ``eth_getLogs`` request, and requests per batch, in a read of a long range.
#: Metered archive nodes refuse a longer range and rate-limit a larger batch.
LOG_SPAN = 10_000
LOG_BATCH = 10


class Rpc(Protocol):
    """Anything that answers JSON-RPC: the live client, or a recording or a replay of it."""

    def call(self, method: str, params: list) -> object: ...


def keccak256(data: bytes) -> bytes:
    digest: bytes = keccak.new(digest_bits=256, data=data).digest()
    return digest


@lru_cache(maxsize=1024)
def selector(signature: str) -> bytes:
    """The 4-byte function selector of ``name(type,...)``."""
    return keccak256(signature.encode())[:4]


def argument_types(signature: str) -> list[str]:
    """The argument types of ``name(type,...)``, with tuples flattened.

    Every supported argument type is static, and a tuple of static types is encoded as its
    members in order, so ``f((address,uint24))`` takes the same words as ``f(address,uint24)``.
    """
    inner = signature.partition("(")[2].replace("(", "").replace(")", "")
    return [kind for kind in inner.split(",") if kind]


def encode_args(types: Sequence[str], args: Sequence[object]) -> bytes:
    out = b""
    for kind, arg in zip(types, args, strict=True):
        if kind == "address":
            out += int(str(arg), 16).to_bytes(32, "big")
        elif kind == "bytes32":
            raw = bytes.fromhex(str(arg).removeprefix("0x"))
            if len(raw) != 32:
                raise ValueError(f"bytes32 argument must be 32 bytes: {arg}")
            out += raw
        elif kind == "bytes4":
            raw = bytes.fromhex(str(arg).removeprefix("0x"))
            if len(raw) != 4:
                raise ValueError(f"bytes4 argument must be 4 bytes: {arg}")
            out += raw.ljust(32, b"\0")
        elif kind.startswith("uint"):
            out += int(str(arg)).to_bytes(32, "big")
        else:
            raise ValueError(f"unsupported argument type {kind}")
    return out


def _word(raw: bytes, i: int) -> bytes:
    if len(raw) < 32 * (i + 1):
        raise ValueError(f"result too short for word {i}: {len(raw)} bytes")
    return raw[32 * i : 32 * (i + 1)]


def decode(types: Sequence[str], raw: bytes) -> list[object]:
    """Decode a call result. Values: addresses as lowercase hex, integers as ``int``."""
    values: list[object] = []
    for i, kind in enumerate(types):
        word = _word(raw, i)
        if kind == "address":
            if any(word[:12]):
                raise ValueError(f"word {i} is not an address")
            values.append("0x" + word[12:].hex())
        elif kind == "bool":
            n = int.from_bytes(word, "big")
            if n > 1:
                raise ValueError(f"word {i} is not a bool")
            values.append(n == 1)
        elif kind == "bytes32":
            values.append("0x" + word.hex())
        elif kind.startswith("uint"):
            bits = int(kind[4:] or 256)
            n = int.from_bytes(word, "big")
            if n >> bits:
                raise ValueError(f"word {i} overflows {kind}")
            values.append(n)
        elif kind.startswith("int"):
            values.append(int.from_bytes(word, "big", signed=True))
        elif kind == "string":
            values.append(_decode_string(raw, i))
        elif kind == "address[]":
            values.append(_decode_addresses(raw, i))
        else:
            raise ValueError(f"unsupported result type {kind}")
    return values


def _decode_addresses(raw: bytes, i: int) -> list[str]:
    offset = int.from_bytes(_word(raw, i), "big")
    if offset % 32 or offset + 32 > len(raw):
        raise ValueError("bad array offset")
    length = int.from_bytes(raw[offset : offset + 32], "big")
    body = raw[offset + 32 : offset + 32 + 32 * length]
    if len(body) != 32 * length:
        raise ValueError("array runs past the result")
    words = [body[32 * n : 32 * (n + 1)] for n in range(length)]
    if any(any(word[:12]) for word in words):
        raise ValueError("an array element is not an address")
    return ["0x" + word[12:].hex() for word in words]


def _decode_string(raw: bytes, i: int) -> str:
    offset = int.from_bytes(_word(raw, i), "big")
    if offset % 32 or offset + 32 > len(raw):
        raise ValueError("bad string offset")
    length = int.from_bytes(raw[offset : offset + 32], "big")
    data = raw[offset + 32 : offset + 32 + length]
    if len(data) != length:
        raise ValueError("string runs past the result")
    return data.decode("utf-8")


@dataclass(frozen=True)
class Read:
    """The outcome of one read: decoded values, or why there are none, and the raw bytes."""

    address: str
    call: str
    args: tuple[str, ...]
    raw: str | None
    values: tuple[object, ...] | None
    error: str | None

    @property
    def ok(self) -> bool:
        return self.values is not None


class EvmReader:
    """Reads one chain at one block. Counts every JSON-RPC request it makes."""

    def __init__(self, rpc: Rpc, chain_id: int, block: int):
        self._rpc = rpc
        self.chain_id = chain_id
        self.block = block
        self._tag = hex(block)
        self.requests = 0

    def at(self, block: int) -> EvmReader:
        """A reader of the same chain at another block, with its own request count."""
        return EvmReader(self._rpc, self.chain_id, block)

    def _request(self, method: str, params: list) -> object:
        self.requests += 1
        return self._rpc.call(method, params)

    def call(
        self,
        address: str,
        signature: str,
        outputs: Sequence[str],
        args: Sequence[object] = (),
    ) -> Read:
        """``eth_call`` a view function. A revert or an undecodable result is a ``Read`` with
        an error, never an exception: absence is evidence too."""
        arg_types = argument_types(signature)
        data = selector(signature) + encode_args(arg_types, args)
        shown_args = tuple(str(a).lower() if isinstance(a, str) else str(a) for a in args)
        try:
            result = self._request(
                "eth_call", [{"to": address, "data": "0x" + data.hex()}, self._tag]
            )
        except CallReverted as exc:
            return Read(address, signature, shown_args, None, None, f"reverted: {exc}")
        return self._read(address, signature, shown_args, outputs, result)

    def calls(
        self,
        address: str,
        signature: str,
        outputs: Sequence[str],
        args_list: Sequence[Sequence[object]],
    ) -> list[Read]:
        """The same view function for many argument lists, as JSON-RPC batches where the
        transport has them. Each request is counted; the answers are in argument order."""
        batch = getattr(self._rpc, "batch", None)
        if batch is None:
            return [self.call(address, signature, outputs, args) for args in args_list]
        arg_types = argument_types(signature)
        reads: list[Read] = []
        for start in range(0, len(args_list), BATCH_SIZE):
            chunk = args_list[start : start + BATCH_SIZE]
            requests = [
                (
                    "eth_call",
                    [
                        {
                            "to": address,
                            "data": "0x" + (selector(signature) + encode_args(arg_types, a)).hex(),
                        },
                        self._tag,
                    ],
                )
                for a in chunk
            ]
            self.requests += len(requests)
            for args, answer in zip(chunk, batch(requests), strict=True):
                shown = tuple(str(a).lower() if isinstance(a, str) else str(a) for a in args)
                if isinstance(answer, CallReverted):
                    reads.append(Read(address, signature, shown, None, None, f"reverted: {answer}"))
                elif isinstance(answer, Exception):
                    raise answer
                else:
                    reads.append(self._read(address, signature, shown, outputs, answer))
        return reads

    def block_timestamp(self) -> int:
        """The pinned block's timestamp, in seconds."""
        return self.timestamp_of(self.block)

    def timestamp_of(self, block: int) -> int:
        """The timestamp of ``block``, in seconds."""
        tag = hex(block)
        header = self._request("eth_getBlockByNumber", [tag, False])
        stamp = header.get("timestamp") if isinstance(header, dict) else None
        if not isinstance(stamp, str) or not stamp.startswith("0x"):
            raise RpcError(f"eth_getBlockByNumber {tag}: no timestamp in {header!r}")
        return int(stamp, 16)

    def logs(
        self, address: str, topics: Sequence[object], from_block: int, to_block: int
    ) -> list[dict[str, object]]:
        """Event logs of ``address`` matching ``topics`` in an inclusive block range.

        Nodes cap the range and the number of results: a refusal is an ``RpcError``.
        """
        query = {
            "address": address,
            "topics": list(topics),
            "fromBlock": hex(from_block),
            "toBlock": hex(to_block),
        }
        result = self._request("eth_getLogs", [query])
        if not isinstance(result, list) or not all(isinstance(log, dict) for log in result):
            raise RpcError(f"eth_getLogs {address}: unexpected result {str(result)[:80]!r}")
        return result

    def logs_between(
        self, address: str, topics: Sequence[object], from_block: int, to_block: int
    ) -> list[dict[str, object]]:
        """Event logs of ``address`` over a long inclusive range, oldest first: one
        ``eth_getLogs`` per ``LOG_SPAN`` blocks, batched where the transport has batches."""
        spans = [
            (start, min(start + LOG_SPAN - 1, to_block))
            for start in range(from_block, to_block + 1, LOG_SPAN)
        ]
        batch = getattr(self._rpc, "batch", None)
        if batch is None:
            return [log for a, b in spans for log in self.logs(address, topics, a, b)]
        found: list[dict[str, object]] = []
        for start in range(0, len(spans), LOG_BATCH):
            requests = [
                (
                    "eth_getLogs",
                    [
                        {
                            "address": address,
                            "topics": list(topics),
                            "fromBlock": hex(a),
                            "toBlock": hex(b),
                        }
                    ],
                )
                for a, b in spans[start : start + LOG_BATCH]
            ]
            self.requests += len(requests)
            for answer in batch(requests):
                if isinstance(answer, Exception):
                    raise answer
                if not isinstance(answer, list):
                    raise RpcError(f"eth_getLogs {address}: unexpected result {str(answer)[:80]!r}")
                found += answer
        return found

    def deployed_at(self, address: str) -> int | None:
        """The first block at which ``address`` has code, by bisection up to the pinned
        block; ``None`` when it has none there. A contract destroyed and created again
        reports one of its creations."""

        def has_code(block: int) -> bool:
            return self._request("eth_getCode", [address, hex(block)]) not in ("0x", None)

        if not has_code(self.block):
            return None
        low, high = 0, self.block
        while low < high:
            middle = (low + high) // 2
            if has_code(middle):
                high = middle
            else:
                low = middle + 1
        return low

    def simulate(
        self, sender: str, address: str, signature: str, args: Sequence[object] = ()
    ) -> Read:
        """``eth_call`` a state-changing function as ``sender``, changing nothing. The read
        is ``ok`` when the call did not revert; its values are empty."""
        data = selector(signature) + encode_args(argument_types(signature), args)
        shown = (f"from {sender.lower()}", *(str(a).lower() for a in args))
        try:
            result = self._request(
                "eth_call",
                [{"from": sender, "to": address, "data": "0x" + data.hex()}, self._tag],
            )
        except CallReverted as exc:
            return Read(address, signature, shown, None, None, f"reverted: {exc}")
        return Read(address, signature, shown, str(result), (), None)

    def _read(
        self,
        address: str,
        signature: str,
        shown_args: tuple[str, ...],
        outputs: Sequence[str],
        result: object,
    ) -> Read:
        name = signature.partition("(")[0]
        if not isinstance(result, str) or not result.startswith("0x"):
            raise RpcError(f"eth_call {name} on {address}: unexpected result {result!r}")
        raw = bytes.fromhex(result[2:])
        if not raw:
            return Read(
                address,
                signature,
                shown_args,
                result,
                None,
                "empty result: no such function, or not a contract",
            )
        try:
            values = tuple(decode(outputs, raw))
        except (ValueError, UnicodeDecodeError) as exc:
            return Read(address, signature, shown_args, result, None, f"undecodable: {exc}")
        return Read(address, signature, shown_args, result, values, None)

    def storage(self, address: str, slot: str) -> Read:
        result = self._request("eth_getStorageAt", [address, slot, self._tag])
        if not isinstance(result, str) or not result.startswith("0x"):
            raise RpcError(f"eth_getStorageAt {address} {slot}: unexpected result {result!r}")
        word = bytes.fromhex(result[2:]).rjust(32, b"\0")
        return Read(address, f"storage[{slot}]", (), result, ("0x" + word.hex(),), None)

    def code(self, address: str) -> bytes:
        """The deployed code at ``address``; empty for an address with none."""
        result = self._request("eth_getCode", [address, self._tag])
        if not isinstance(result, str) or not result.startswith("0x"):
            raise RpcError(f"eth_getCode {address}: unexpected result {result!r}")
        return bytes.fromhex(result[2:])

    def code_hash(self, address: str) -> Read:
        """Keccak-256 of the deployed code, as ``cast codehash`` reports it."""
        result = self._request("eth_getCode", [address, self._tag])
        if not isinstance(result, str) or not result.startswith("0x"):
            raise RpcError(f"eth_getCode {address}: unexpected result {result!r}")
        code = bytes.fromhex(result[2:])
        if not code:
            return Read(address, "eth_getCode", (), None, None, "no code: not a contract")
        return Read(address, "eth_getCode", (), None, ("0x" + keccak256(code).hex(),), None)
