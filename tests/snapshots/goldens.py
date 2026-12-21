"""Write the oracle and exit checks' golden files next to the recorded market snapshots.

    uv run python -m tests.snapshots.goldens

Run it after a change to src/riskdesk/checks/oracle.py, src/riskdesk/checks/exit.py or the snapshots, read the diff by
hand, and commit it with the change: the golden files are the reviewed answers.
"""

from __future__ import annotations

from pathlib import Path

from riskdesk.checks.exit import check_exit
from riskdesk.checks.oracle import check_oracle
from riskdesk.schema.market_config import Market, MarketQuote, Vault, VaultV2, dumps
from tests.snapshots import record_quotes
from tests.snapshots.record import HERE


def documents() -> list[Path]:
    return sorted(HERE.glob("*/market-*.expected.json"))


def golden_for(document: Path) -> Path:
    return document.with_name(document.name.replace(".expected.json", ".oracle.json"))


def render(document: Path) -> str:
    return dumps(check_oracle(Market.model_validate_json(document.read_text())))


def exit_golden_for(document: Path) -> Path:
    return document.with_name(document.name.replace(".expected.json", ".exit.json"))


def vaults() -> list[Vault | VaultV2]:
    """Every recorded vault: the exit check keeps the ones on the market's chain."""
    found: list[Vault | VaultV2] = []
    for path in sorted(HERE.glob("*/vault-*.expected.json")):
        text = path.read_text()
        model = VaultV2 if '"kind": "morpho_vault_v2"' in text else Vault
        found.append(model.model_validate_json(text))
    return found


def quote_for(market: Market) -> MarketQuote | None:
    """The market's recorded sale quote; the idle market has none."""
    path = record_quotes.path_for(market.chain_id, market.market_id).with_suffix(".quote.json")
    return MarketQuote.model_validate_json(path.read_text()) if path.exists() else None


def render_exit(document: Path) -> str:
    market = Market.model_validate_json(document.read_text())
    return dumps(check_exit(market, vaults(), quote=quote_for(market)))


def main() -> None:
    for document in documents():
        golden_for(document).write_text(render(document))
        exit_golden_for(document).write_text(render_exit(document))
        print(golden_for(document).relative_to(HERE), exit_golden_for(document).name)


if __name__ == "__main__":
    main()
