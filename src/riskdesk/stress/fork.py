"""A local Anvil fork of one block, and the few calls the runner makes on it."""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
from collections.abc import Sequence
from types import TracebackType
from typing import Protocol, Self

import httpx

from riskdesk.adapters.evm import (
    argument_types,
    decode,
    encode_args,
    keccak256,
    selector,
)
from riskdesk.adapters.jsonrpc import CallReverted, JsonRpc, RpcError

START_TIMEOUT = 120.0
#: Seconds between two blocks on the fork. Fixed, so interest accrues the same on every run.
BLOCK_SECONDS = 12


class TransactionReverted(RpcError):
    """A transaction sent to the fork was mined and reverted, or was refused."""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


class ForkEngine(Protocol):
    """What the runner needs from a fork: Anvil (``Fork``) or revm (``RevmFork``)."""

    block: int

    def call(
        self, to: str, signature: str, outputs: Sequence[str], args: Sequence[object] = ()
    ) -> list[object]: ...
    def try_call(
        self, to: str, signature: str, outputs: Sequence[str], args: Sequence[object] = ()
    ) -> list[object] | None: ...
    def call_data(self, to: str, data: bytes) -> bytes: ...
    def timestamp(self) -> int: ...
    def storage(self, address: str, slot: int) -> int: ...
    def send(self, sender: str, to: str, data: bytes, what: str) -> dict[str, object]: ...
    def set_storage(self, address: str, slot: int, value: int) -> None: ...
    def set_code(self, address: str, code: bytes) -> None: ...
    def set_eth(self, address: str, wei: int) -> None: ...
    def skip(self, seconds: int) -> None: ...
    def snapshot(self) -> str: ...
    def revert(self, snapshot: str) -> None: ...
    def deal(self, token: str, holder: str, amount: int) -> None: ...


class Fork:
    """Anvil forking ``upstream_url`` at ``block``. Use as a context manager.

    Every account is impersonated: the fork signs nothing and no key exists. The fork
    listens on 127.0.0.1 and is the only place a transaction is ever sent.
    """

    def __init__(self, upstream_url: str, block: int, anvil: str | None = None):
        binary = anvil or shutil.which("anvil")
        if binary is None:
            raise RpcError("anvil not found on PATH; install Foundry (see .tool-versions)")
        self.block = block
        port = _free_port()
        self.url = f"http://127.0.0.1:{port}"
        self._command = [
            binary,
            "--fork-url",
            upstream_url,
            "--fork-block-number",
            str(block),
            "--port",
            str(port),
            "--accounts",
            "0",
            "--no-mining",
            # Anvil would keep fork state on disk and answer the next run from there.
            "--no-storage-caching",
            "--no-rate-limit",
            "--retries",
            "0",
            "--timeout",
            "600000",
            "--silent",
        ]
        self._process: subprocess.Popen[bytes] | None = None
        # The fork is on this machine: the one client that may send a transaction.
        self.rpc = JsonRpc(self.url, timeout=600, local_fork=True)

    def __enter__(self) -> Self:
        self._process = subprocess.Popen(
            self._command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        deadline = time.monotonic() + START_TIMEOUT
        while True:
            try:
                httpx.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId"})
                break
            except httpx.TransportError:
                if self._process.poll() is not None:
                    raise RpcError("anvil exited before it answered") from None
                if time.monotonic() > deadline:
                    self.__exit__(None, None, None)
                    raise RpcError("anvil did not answer in time") from None
                time.sleep(0.2)
        self.rpc.call("anvil_autoImpersonateAccount", [True])
        self.rpc.call("anvil_setBlockTimestampInterval", [BLOCK_SECONDS])
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None

    # ------------------------------------------------------------------ reads

    def call(
        self, to: str, signature: str, outputs: Sequence[str], args: Sequence[object] = ()
    ) -> list[object]:
        """``eth_call`` at the fork's latest block. A revert raises ``CallReverted``."""
        data = selector(signature) + encode_args(argument_types(signature), args)
        result = self.rpc.call("eth_call", [{"to": to, "data": "0x" + data.hex()}, "latest"])
        return decode(outputs, bytes.fromhex(str(result)[2:]))

    def call_data(self, to: str, data: bytes) -> bytes:
        """``eth_call`` with raw calldata at the fork's latest block; the raw answer."""
        result = self.rpc.call("eth_call", [{"to": to, "data": "0x" + data.hex()}, "latest"])
        return bytes.fromhex(str(result)[2:])

    def try_call(
        self, to: str, signature: str, outputs: Sequence[str], args: Sequence[object] = ()
    ) -> list[object] | None:
        """``call``, or None where the call reverts or answers nothing decodable."""
        try:
            return self.call(to, signature, outputs, args)
        except (CallReverted, ValueError):
            return None
        except RpcError as exc:
            if "revert" in str(exc).lower():
                return None
            raise

    def timestamp(self) -> int:
        header = self.rpc.call("eth_getBlockByNumber", ["latest", False])
        assert isinstance(header, dict)
        return int(str(header["timestamp"]), 16)

    def storage(self, address: str, slot: int) -> int:
        return int(str(self.rpc.call("eth_getStorageAt", [address, hex(slot), "latest"])), 16)

    # ----------------------------------------------------------------- writes

    def send(self, sender: str, to: str, data: bytes, what: str) -> dict[str, object]:
        """Send a transaction from ``sender``, mine one block with it, return its receipt.

        The fork mines only when told to, so one transaction is one block and the block
        times are the same on every run.
        """
        request = {"from": sender, "to": to, "data": "0x" + data.hex(), "gas": hex(8_000_000)}
        try:
            tx_hash = self.rpc.call("eth_sendTransaction", [request])
        except RpcError as exc:
            raise TransactionReverted(f"{what}: {exc}") from None
        self.rpc.call("evm_mine", [])
        receipt = self.rpc.call("eth_getTransactionReceipt", [tx_hash])
        if not isinstance(receipt, dict) or receipt.get("status") != "0x1":
            raise TransactionReverted(f"{what} reverted on the fork")
        return receipt

    def set_storage(self, address: str, slot: int, value: int) -> None:
        self.rpc.call(
            "anvil_setStorageAt", [address, hex(slot), "0x" + value.to_bytes(32, "big").hex()]
        )

    def set_code(self, address: str, code: bytes) -> None:
        self.rpc.call("anvil_setCode", [address, "0x" + code.hex()])

    def set_eth(self, address: str, wei: int) -> None:
        self.rpc.call("anvil_setBalance", [address, hex(wei)])

    def skip(self, seconds: int) -> None:
        """Mine one block ``seconds`` after the latest one."""
        self.rpc.call("evm_setNextBlockTimestamp", [self.timestamp() + seconds])
        self.rpc.call("evm_mine", [])

    def snapshot(self) -> str:
        return str(self.rpc.call("evm_snapshot", []))

    def revert(self, snapshot: str) -> None:
        if self.rpc.call("evm_revert", [snapshot]) is not True:
            raise RpcError("the fork did not revert to its snapshot")

    def deal(self, token: str, holder: str, amount: int) -> None:
        """Give ``holder`` a balance of ``amount`` of ``token`` by writing its storage.

        The balance slot is found by trial: Solidity and Vyper mapping layouts, slots 0 to
        29. A token whose balance is stored another way raises.
        """
        key = int(holder, 16).to_bytes(32, "big")
        for slot in range(30):
            index = slot.to_bytes(32, "big")
            for location in (keccak256(key + index), keccak256(index + key)):
                where = int.from_bytes(location, "big")
                before = self.storage(token, where)
                self.set_storage(token, where, amount)
                held = self.try_call(token, "balanceOf(address)", ["uint256"], [holder])
                if held is not None and held[0] == amount:
                    return
                self.set_storage(token, where, before)
        raise RpcError(f"cannot find the balance slot of token {token}")


def calldata(signature: str, args: Sequence[object] = (), tail: bytes = b"") -> bytes:
    """Selector and static arguments of ``signature``; ``tail`` holds a trailing dynamic one.

    A trailing ``bytes`` argument is left out of the static types: the caller passes its
    offset as the last static argument and its encoding as ``tail``.
    """
    types = [kind for kind in argument_types(signature) if kind != "bytes"]
    return (
        selector(signature)
        + encode_args([*types, *["uint256"] * (len(args) - len(types))], args)
        + tail
    )


def constant_oracle(price: int) -> bytes:
    """Runtime bytecode that answers every call with ``price`` as one 32-byte word."""
    # PUSH32 price, PUSH1 0, MSTORE, PUSH1 32, PUSH1 0, RETURN
    return b"\x7f" + price.to_bytes(32, "big") + bytes.fromhex("60005260206000f3")
