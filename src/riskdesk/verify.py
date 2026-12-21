"""Re-execute the evidence in a risk desk document against a node and compare.

Every document the readers write carries, next to each value, the reads it came from: the
contract, the call, its arguments and the raw answer, at the document's chain and block.
``verify`` makes each of those reads again and compares the answers. It also checks, with
no node, that each directly observed value is present in the raw answer it cites.

What it cannot show: that a *derived* value was computed correctly from its reads. That
takes running the reader again at the same block.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from riskdesk.adapters.evm import (
    BATCH_SIZE,
    Rpc,
    argument_types,
    encode_args,
    keccak256,
    selector,
)
from riskdesk.adapters.jsonrpc import CallReverted, RpcError

EVIDENCE_KEYS = {"kind", "address", "call", "args", "raw", "error"}
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
HEX = re.compile(r"0x(?:[0-9a-fA-F]{2})+")
INTEGER = re.compile(r"-?\d+")
STORAGE = re.compile(r"storage\[(0x[0-9a-fA-F]+)\]")
AT_BLOCK = re.compile(r"block (\d+)")
ROUND_CALL = "getRoundData(uint80)"

Check = Callable[[object], str | None]  # the node's answer -> what differs, or None


@dataclass(frozen=True)
class Call:
    """One read to make again: where, what, and how to judge the answer."""

    pointer: str
    chain_id: int
    block: int
    address: str
    call: str
    args: tuple[str, ...]
    method: str
    params: tuple[Any, ...]
    check: Check = field(compare=False)

    @property
    def calldata(self) -> str | None:
        if self.method != "eth_call":
            return None
        return str(self.params[0]["data"])


@dataclass(frozen=True)
class Difference:
    """A read whose answer differs, a read that could not be made, or a value that is not
    in the answer it cites."""

    pointer: str
    chain_id: int
    block: int
    address: str | None
    call: str
    args: tuple[str, ...]
    calldata: str | None
    detail: str

    def to_json(self) -> dict[str, object]:
        return {
            "pointer": self.pointer,
            "chain_id": self.chain_id,
            "block": self.block,
            "address": self.address,
            "call": self.call,
            "args": list(self.args),
            "calldata": self.calldata,
            "detail": self.detail,
        }


@dataclass
class Plan:
    """What one or more documents ask a verifier to do."""

    calls: list[Call] = field(default_factory=list)
    #: Evidence that is not a read of chain state, by kind: nothing to re-execute.
    not_reexecuted: dict[str, int] = field(default_factory=dict)
    values_consistent: int = 0
    values_not_checked: int = 0
    inconsistent: list[Difference] = field(default_factory=list)

    def _skip(self, why: str) -> None:
        self.not_reexecuted[why] = self.not_reexecuted.get(why, 0) + 1


@dataclass
class Result:
    plan: Plan
    matched: int = 0
    mismatched: list[Difference] = field(default_factory=list)
    failed: list[Difference] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        """0 every read matches; 1 a read or a value differs; 3 a read could not be made."""
        if self.mismatched or self.plan.inconsistent:
            return 1
        return 3 if self.failed else 0

    def to_json(self) -> dict[str, object]:
        plan = self.plan
        return {
            "calls": {
                "matched": self.matched,
                "mismatched": len(self.mismatched),
                "failed": len(self.failed),
            },
            "values": {
                "consistent": plan.values_consistent,
                "inconsistent": len(plan.inconsistent),
                "not_checked": plan.values_not_checked,
            },
            "not_reexecuted": dict(sorted(plan.not_reexecuted.items())),
            "mismatches": [d.to_json() for d in self.mismatched],
            "inconsistent_values": [d.to_json() for d in plan.inconsistent],
            "failures": [d.to_json() for d in self.failed],
        }


def _is_evidence(node: object) -> bool:
    return isinstance(node, dict) and {"kind", "call"} <= set(node) <= EVIDENCE_KEYS


def _is_observed(node: object) -> bool:
    return isinstance(node, dict) and {"status", "evidence"} <= set(node)


def _tag(block: int) -> str:
    return hex(block)


def _same_hex(recorded: str) -> Check:
    def check(answer: object) -> str | None:
        if isinstance(answer, CallReverted):
            return f"the call reverts ({answer}); the document records {recorded}"
        if str(answer).lower() != recorded.lower():
            return f"the node answers {answer}; the document records {recorded}"
        return None

    return check


def _reverts(answer: object) -> str | None:
    if isinstance(answer, CallReverted):
        return None
    return f"the node answers {answer}; the document records a revert"


def _code(expect_code: bool, code_hash: str | None) -> Check:
    def check(answer: object) -> str | None:
        code = bytes.fromhex(str(answer).removeprefix("0x"))
        if not expect_code:
            return "the address has code; the document records none" if code else None
        if not code:
            return "the address has no code; the document records a contract"
        found = "0x" + keccak256(code).hex()
        if code_hash is not None and found != code_hash.lower():
            return f"the code hash is {found}; the document records {code_hash}"
        return None

    return check


def _event(address: str, signature: str, topics: list[str], block: int | None) -> Check:
    topic0 = "0x" + keccak256(signature.encode()).hex()

    def matches(log: object) -> bool:
        if not isinstance(log, dict) or str(log.get("address", "")).lower() != address.lower():
            return False
        found = [str(t).lower() for t in log.get("topics") or []]
        if not found or found[0] != topic0 or len(found) <= len(topics):
            return False
        if any(f[-len(t) + 2 :] != t[2:].lower() for f, t in zip(found[1:], topics, strict=False)):
            return False
        return block is None or int(str(log.get("blockNumber")), 16) == block

    def check(answer: object) -> str | None:
        logs = answer.get("logs") if isinstance(answer, dict) else None
        if not isinstance(logs, list):
            return "the node has no receipt for the transaction"
        if not any(matches(log) for log in logs):
            return f"the transaction has no {signature.partition('(')[0]} log with these topics"
        return None

    return check


def _round(round_id: str, answer_: str, updated_at: int) -> Check:
    def check(answer: object) -> str | None:
        if isinstance(answer, CallReverted):
            return f"the call reverts ({answer}); the document records a round"
        raw = bytes.fromhex(str(answer).removeprefix("0x"))
        if len(raw) < 160:
            return f"the node answers {answer}; the document records a round"
        found = (
            int.from_bytes(raw[0:32], "big"),
            int.from_bytes(raw[32:64], "big", signed=True),
            int.from_bytes(raw[96:128], "big"),
        )
        if found != (int(round_id), int(answer_), updated_at):
            return (
                f"the node answers round {found[0]}, answer {found[1]}, updated {found[2]}; "
                f"the document records {round_id}, {answer_}, {updated_at}"
            )
        return None

    return check


def _leaves(value: object) -> Iterator[object]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _in_answer(leaf: object, raw: bytes) -> bool | None:
    """Whether a value is present in a raw answer; ``None`` when that cannot be judged.

    A boolean is an interpretation of an answer (``has a blacklist``), not a word of it, and
    a fraction is computed, so neither is judged.
    """
    words = {int.from_bytes(raw[i : i + 32], "big") for i in range(0, len(raw) - 31, 32)}
    if leaf is None or isinstance(leaf, bool | float):
        return None
    if isinstance(leaf, int):
        return leaf % (1 << 256) in words
    text = str(leaf)
    if ADDRESS.fullmatch(text):
        return int(text, 16) in words
    if HEX.fullmatch(text):
        return bytes.fromhex(text[2:]) in raw
    if INTEGER.fullmatch(text) and int(text) % (1 << 256) in words:
        return True
    return text.encode() in raw


class _Walker:
    def __init__(self) -> None:
        self.plan = Plan()

    def walk(self, node: object, pointer: str, chain_id: int | None, block: int | None) -> None:
        if isinstance(node, list):
            for i, item in enumerate(node):
                self.walk(item, f"{pointer}/{i}", chain_id, block)
            return
        if not isinstance(node, dict):
            return
        if isinstance(node.get("chain_id"), int) and isinstance(node.get("block"), int):
            chain_id, block = node["chain_id"], node["block"]
        if _is_evidence(node):
            self._evidence(node, pointer, chain_id, block, None)
            return
        if _is_observed(node):
            self._observed(node, pointer, chain_id, block)
            return
        for key, item in node.items():
            self.walk(item, f"{pointer}/{key}", chain_id, block)

    def _observed(
        self, node: dict[str, Any], pointer: str, chain_id: int | None, block: int | None
    ) -> None:
        cites = node["evidence"] if isinstance(node["evidence"], list) else []
        value = node.get("value")
        single = cites[0] if len(cites) == 1 and _is_evidence(cites[0]) else None
        code_hash = (
            value
            if single and single["kind"] == "code" and isinstance(value, str) and HEX.match(value)
            else None
        )
        for i, cite in enumerate(cites):
            if _is_evidence(cite):
                self._evidence(cite, f"{pointer}/evidence/{i}", chain_id, block, code_hash, value)
        if node.get("status") == "ok" and single and single["kind"] in ("eth_call", "storage"):
            self._value(node, single, pointer, chain_id, block)
        elif node.get("status") == "ok":
            self.plan.values_not_checked += 1
        self.walk(value, f"{pointer}/value", chain_id, block)

    def _value(
        self,
        node: dict[str, Any],
        cite: dict[str, Any],
        pointer: str,
        chain_id: int | None,
        block: int | None,
    ) -> None:
        raw_hex = cite.get("raw")
        if not isinstance(raw_hex, str) or not HEX.fullmatch(raw_hex):
            self.plan.values_not_checked += 1
            return
        raw = bytes.fromhex(raw_hex[2:])
        judged = [_in_answer(leaf, raw) for leaf in _leaves(node.get("value"))]
        if False in judged:
            self.plan.inconsistent.append(
                Difference(
                    pointer=f"{pointer}/value",
                    chain_id=chain_id or 0,
                    block=block or 0,
                    address=cite.get("address"),
                    call=str(cite["call"]),
                    args=tuple(cite.get("args") or ()),
                    calldata=None,
                    detail=f"the value {node.get('value')!r} is not in the raw answer {raw_hex}",
                )
            )
        elif True in judged:
            self.plan.values_consistent += 1
        else:
            self.plan.values_not_checked += 1

    def _evidence(
        self,
        cite: dict[str, Any],
        pointer: str,
        chain_id: int | None,
        block: int | None,
        code_hash: str | None,
        value: object = None,
    ) -> None:
        kind, call = str(cite["kind"]), str(cite["call"])
        address, args = cite.get("address"), tuple(str(a) for a in cite.get("args") or ())
        raw, error = cite.get("raw"), cite.get("error")
        if kind in ("derived", "constant") and not (address and raw and args):
            self.plan._skip(kind)
            return
        if chain_id is None or block is None or not isinstance(address, str):
            self.plan._skip("no chain, block or address")
            return

        def add(method: str, params: tuple[Any, ...], check: Check, where: str = pointer) -> None:
            self.plan.calls.append(
                Call(where, chain_id, block, address, call, args, method, params, check)
            )

        if kind == "derived":  # an event: the raw answer is the transaction that logged it
            at = AT_BLOCK.fullmatch(args[-1])
            topics = list(args[:-1] if at else args)
            check = _event(address, call, topics, int(at.group(1)) if at else None)
            add("eth_getTransactionReceipt", (raw,), check)
        elif kind == "code":
            add("eth_getCode", (address, _tag(block)), _code(error is None, code_hash))
        elif kind == "storage":
            slot = STORAGE.fullmatch(call)
            if slot is None or not isinstance(raw, str):
                self.plan._skip("storage read without a slot or an answer")
                return
            add("eth_getStorageAt", (address, slot.group(1), _tag(block)), _same_hex(raw))
        elif call == ROUND_CALL and raw is None and error is None:
            self._rounds(cite, pointer, chain_id, block, value)
        else:
            # A simulated call names its sender first: ``from 0x...``.
            sender = args[0].removeprefix("from ") if args and args[0].startswith("from ") else None
            try:
                types = argument_types(call)
                data = selector(call) + encode_args(types, args[1:] if sender else args)
            except ValueError:
                self.plan._skip("call with arguments this verifier cannot encode")
                return
            target = {"to": address, "data": "0x" + data.hex()}
            request = ({"from": sender, **target} if sender else target, _tag(block))
            if isinstance(raw, str):
                add("eth_call", request, _same_hex(raw))
            elif isinstance(error, str) and error.startswith("reverted"):
                add("eth_call", request, _reverts)
            else:
                self.plan._skip("call without a recorded answer")

    def _rounds(
        self, cite: dict[str, Any], pointer: str, chain_id: int, block: int, value: object
    ) -> None:
        """A range of rounds is cited once; each round in the value is read again."""
        rounds = value if isinstance(value, list) else []
        address = str(cite["address"])
        for i, item in enumerate(rounds):
            if not isinstance(item, dict) or not {"round_id", "answer", "updated_at"} <= set(item):
                continue
            round_id = str(item["round_id"])
            data = selector(ROUND_CALL) + encode_args(["uint80"], [round_id])
            where = pointer.rpartition("/evidence/")[0] + f"/value/{i}"
            self.plan.calls.append(
                Call(
                    where,
                    chain_id,
                    block,
                    address,
                    ROUND_CALL,
                    (round_id,),
                    "eth_call",
                    ({"to": address, "data": "0x" + data.hex()}, _tag(block)),
                    _round(round_id, str(item["answer"]), int(item["updated_at"])),
                )
            )
        if not rounds:
            self.plan._skip("round range with no rounds")


def plan(documents: Mapping[str, object]) -> Plan:
    """What to re-execute for ``documents`` (name -> parsed JSON), and the offline value check.

    A pointer in the result is the document's name followed by a JSON Pointer.
    """
    walker = _Walker()
    for name, document in documents.items():
        walker.walk(document, name + "#", None, None)
    return walker.plan


def _difference(call: Call, detail: str) -> Difference:
    return Difference(
        call.pointer,
        call.chain_id,
        call.block,
        call.address,
        call.call,
        call.args,
        call.calldata,
        detail,
    )


def _answers(rpc: Rpc, requests: list[tuple[str, list]]) -> list[object]:
    batch = getattr(rpc, "batch", None)
    if batch is not None:
        answers: list[object] = []
        for start in range(0, len(requests), BATCH_SIZE):
            answers.extend(batch(requests[start : start + BATCH_SIZE]))
        return answers
    answers = []
    for method, params in requests:
        try:
            answers.append(rpc.call(method, params))
        except RpcError as exc:
            answers.append(exc)
    return answers


def verify(todo: Plan, rpc_for: Callable[[int], Rpc | None]) -> Result:
    """Make every read in ``todo`` again. ``rpc_for`` gives the node for a chain id, or None.

    The same read cited from several places is made once.
    """
    result = Result(todo)
    by_chain: dict[int, list[Call]] = {}
    for call in todo.calls:
        by_chain.setdefault(call.chain_id, []).append(call)
    for chain_id, calls in sorted(by_chain.items()):
        rpc = rpc_for(chain_id)
        problem = None if rpc is not None else f"no RPC endpoint for chain {chain_id}"
        if rpc is not None:
            try:
                served = int(str(rpc.call("eth_chainId", [])), 16)
                if served != chain_id:
                    problem = f"the endpoint serves chain {served}, not chain {chain_id}"
            except RpcError as exc:
                problem = f"the endpoint does not answer: {exc}"
        if problem is not None or rpc is None:
            result.failed.extend(_difference(call, str(problem)) for call in calls)
            continue
        unique: dict[tuple[str, str], tuple[str, list]] = {}
        for call in calls:
            unique.setdefault((call.method, repr(call.params)), (call.method, list(call.params)))
        try:
            answers = dict(zip(unique, _answers(rpc, list(unique.values())), strict=True))
        except RpcError as exc:
            result.failed.extend(_difference(call, f"the read failed: {exc}") for call in calls)
            continue
        for call in calls:
            answer = answers[(call.method, repr(call.params))]
            if isinstance(answer, RpcError) and not isinstance(answer, CallReverted):
                result.failed.append(_difference(call, f"the read failed: {answer}"))
                continue
            differs = call.check(answer)
            if differs is None:
                result.matched += 1
            else:
                result.mismatched.append(_difference(call, differs))
    return result
