"""A fork of one block executed in process on revm, by the ``lendprint-sim`` binary.

Same calls as the Anvil ``Fork``, so the runner does not know which engine it drives.
The binary reads chain state through the local read-only relay, keeps every change in
memory and mines one block per transaction, twelve seconds apart, as the Anvil fork does.
It starts in milliseconds and needs no port of its own: commands go over its standard
input and output, one JSON line each.

Anvil stays the reference: a test runs the stored scenarios on both and compares.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Self

from riskdesk.adapters.evm import (
    argument_types,
    decode,
    encode_args,
    keccak256,
    selector,
)
from riskdesk.adapters.jsonrpc import CallReverted, RpcError
from riskdesk.stress.fork import BLOCK_SECONDS, TransactionReverted

#: Where ``make sim`` builds the binary.
BUILT = Path(__file__).resolve().parents[3] / "sim" / "target" / "release" / "lendprint-sim"


def find_sim(path: str | None = None) -> str:
    """The binary: ``path``, ``RISKDESK_SIM``, the repository build, or ``PATH``."""
    for candidate in (path, os.environ.get("RISKDESK_SIM"), str(BUILT)):
        if candidate and Path(candidate).is_file():
            return candidate
    found = shutil.which("lendprint-sim")
    if found is None:
        raise RpcError("lendprint-sim not found: run `make sim` (needs Rust), or set RISKDESK_SIM")
    return found


class RevmFork:
    """The revm engine forking ``upstream_url`` (the local relay) at ``block``."""

    def __init__(
        self, upstream_url: str, block: int, chain_id: int = 1, binary: str | None = None
    ) -> None:
        self.block = block
        self._command = [
            find_sim(binary),
            "--upstream",
            upstream_url,
            "--block",
            str(block),
            "--chain-id",
            str(chain_id),
            "--block-seconds",
            str(BLOCK_SECONDS),
        ]
        self._process: subprocess.Popen[str] | None = None

    def __enter__(self) -> Self:
        self._process = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._ask({"op": "block"})  # fails here if the fork could not open
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._process is not None:
            if self._process.stdin:
                self._process.stdin.close()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None

    def _ask(self, command: dict[str, Any]) -> dict[str, Any]:
        process = self._process
        if process is None:
            raise RpcError("the revm fork is not running")
        stdin: IO[str] | None = process.stdin
        stdout: IO[str] | None = process.stdout
        assert stdin is not None and stdout is not None
        try:
            stdin.write(json.dumps(command) + "\n")
            stdin.flush()
        except BrokenPipeError:
            pass
        line = stdout.readline()
        if not line:
            error = process.stderr.read() if process.stderr else ""
            raise RpcError(f"the revm fork stopped: {error.strip() or 'no message'}")
        answer: dict[str, Any] = json.loads(line)
        return answer

    def _result(self, command: dict[str, Any]) -> Any:
        answer = self._ask(command)
        if not answer.get("ok"):
            raise RpcError(str(answer.get("error")))
        return answer["result"]

    # ------------------------------------------------------------------ reads

    def call(
        self, to: str, signature: str, outputs: Sequence[str], args: Sequence[object] = ()
    ) -> list[object]:
        data = selector(signature) + encode_args(argument_types(signature), args)
        return decode(outputs, self.call_data(to, data))

    def call_data(self, to: str, data: bytes) -> bytes:
        """A call with raw calldata on the engine's current state; the raw answer."""
        answer = self._ask({"op": "call", "to": to, "data": "0x" + data.hex()})
        if not answer.get("ok"):
            if "revert" in answer:
                raise CallReverted(f"eth_call: {answer['error']}")
            raise RpcError(str(answer.get("error")))
        return bytes.fromhex(str(answer["result"])[2:])

    def try_call(
        self, to: str, signature: str, outputs: Sequence[str], args: Sequence[object] = ()
    ) -> list[object] | None:
        try:
            return self.call(to, signature, outputs, args)
        except (CallReverted, ValueError):
            return None

    def timestamp(self) -> int:
        return int(self._result({"op": "block"})["timestamp"])

    def storage(self, address: str, slot: int) -> int:
        return int(str(self._result({"op": "storage", "address": address, "slot": hex(slot)})), 16)

    def requests(self) -> int:
        """Reads the engine sent to the relay."""
        return int(self._result({"op": "stats"})["requests"])

    # ----------------------------------------------------------------- writes

    def send(self, sender: str, to: str, data: bytes, what: str) -> dict[str, object]:
        answer = self._ask(
            {"op": "send", "from": sender, "to": to, "data": "0x" + data.hex(), "gas": 8_000_000}
        )
        if not answer.get("ok"):
            error = str(answer.get("error"))
            if error.startswith("invalid transaction"):
                raise TransactionReverted(f"{what}: {error}")
            raise RpcError(f"{what}: {error}")
        receipt: dict[str, object] = answer["result"]
        if receipt.get("status") != "0x1":
            raise TransactionReverted(f"{what} reverted on the fork")
        return receipt

    def set_storage(self, address: str, slot: int, value: int) -> None:
        self._result(
            {"op": "set_storage", "address": address, "slot": hex(slot), "value": hex(value)}
        )

    def set_code(self, address: str, code: bytes) -> None:
        self._result({"op": "set_code", "address": address, "code": "0x" + code.hex()})

    def set_eth(self, address: str, wei: int) -> None:
        self._result({"op": "set_balance", "address": address, "wei": hex(wei)})

    def skip(self, seconds: int) -> None:
        self._result({"op": "skip", "seconds": seconds})

    def snapshot(self) -> str:
        return str(self._result({"op": "snapshot"}))

    def revert(self, snapshot: str) -> None:
        if self._result({"op": "revert", "id": snapshot}) is not True:
            raise RpcError("the fork did not revert to its snapshot")

    def deal(self, token: str, holder: str, amount: int) -> None:
        """As the Anvil fork: find the balance slot by trial and write it."""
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
