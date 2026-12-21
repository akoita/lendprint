"""A hand-built chain for reader tests: contracts with getters, code and storage slots."""

from riskdesk.adapters.evm import selector
from riskdesk.adapters.jsonrpc import CallReverted


def addr(n: int) -> str:
    return "0x" + n.to_bytes(20, "big").hex()


def word(value: int | str) -> str:
    n = int(value, 16) if isinstance(value, str) else value
    return n.to_bytes(32, "big").hex()


def addresses(items: list[str]) -> str:
    return word(len(items)) + "".join(word(a) for a in items)


class Chain:
    """A node serving hand-built contracts: getters by signature, code and storage slots."""

    def __init__(self):
        self.codes: dict[str, bytes] = {}
        self.getters: dict[tuple[str, str], object] = {}
        self.slots: dict[tuple[str, str], str] = {}
        #: Event logs, oldest first: each with ``address``, ``blockNumber`` and ``topics``.
        self.logs: list[dict[str, object]] = []
        #: The block at which a contract got its code; absent: it always had it.
        self.created: dict[str, int] = {}
        #: Who may call a function without a revert: (contract, selector) -> senders.
        self.allowed: dict[tuple[str, str], set[str]] = {}

    def contract(self, address: str, code: bytes = b"\x60\x80", **getters: object) -> str:
        """``getters`` maps a signature (``owner__`` for ``owner()``) to its encoded answer."""
        self.codes[address] = code
        for name, answer in getters.items():
            signature = name.replace("__", "()") if name.endswith("__") else name
            self.getters[(address, selector(signature).hex())] = answer
        return address

    def call(self, method: str, params: list) -> object:
        if method == "eth_getCode":
            if int(params[1], 16) < self.created.get(params[0], 0):
                return "0x"
            return "0x" + self.codes.get(params[0], b"").hex()
        if method == "eth_getLogs":
            query = params[0]
            low, high = int(query["fromBlock"], 16), int(query["toBlock"], 16)
            return [
                log
                for log in self.logs
                if log["address"] == query["address"]
                and low <= int(str(log["blockNumber"]), 16) <= high
                and log["topics"][0] in query["topics"][0]  # type: ignore[index]
            ]
        if method == "eth_getStorageAt":
            return "0x" + self.slots.get((params[0], params[1]), "00" * 32)
        assert method == "eth_call", method
        to, data = params[0]["to"], params[0]["data"]
        senders = self.allowed.get((to, data[2:10]))
        if senders is not None:
            if params[0].get("from") not in senders:
                raise CallReverted("eth_call: execution reverted")
            return "0x"
        answer = self.getters.get((to, data[2:10]))
        if answer is None:
            raise CallReverted("eth_call: execution reverted")
        return "0x" + (answer(data[10:]) if callable(answer) else str(answer))
