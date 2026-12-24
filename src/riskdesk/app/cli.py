"""``riskdesk`` command line."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from riskdesk import __version__, watch
from riskdesk.adapters.chainlink import ChainlinkFeed, JsonRpc, RpcError
from riskdesk.adapters.clock import SystemClock
from riskdesk.adapters.evm import EvmReader, Rpc
from riskdesk.adapters.feed_history import DAY, read_feed_history
from riskdesk.adapters.jsonrpc import RecordingRpc, ReplayRpc
from riskdesk.adapters.market_quote import read_market_quote
from riskdesk.adapters.morpho_api import MorphoApi
from riskdesk.adapters.morpho_discovery import rank_markets, rank_vaults
from riskdesk.adapters.notifiers import OutboxNotifier, WebhookNotifier, to_json
from riskdesk.adapters.openai_responses import OpenAIResponses
from riskdesk.adapters.sqlite_store import SqliteFindingStore
from riskdesk.adapters.token_backing import BackingReader
from riskdesk.adapters.token_control import ControlReader
from riskdesk.adapters.token_supply import read_token_supply
from riskdesk.analyst.agent import AGENT, explain
from riskdesk.analyst.eval import load_cases, misses, run_eval
from riskdesk.analyst.port import ModelError, ModelProvider
from riskdesk.analyst.recorded import RecordingProvider, ReplayProvider
from riskdesk.analyst.runtime import Runtime, ToolRefused, TripwireHit
from riskdesk.app.collect import collect, refresh
from riskdesk.app.services import check_feed, morpho_at, open_chain
from riskdesk.app.settings import Settings
from riskdesk.backtest import dumps as dump_scoreboard
from riskdesk.backtest import render as render_scoreboard
from riskdesk.backtest import scoreboard
from riskdesk.checks.backing import check_backing
from riskdesk.checks.control import check_control
from riskdesk.checks.exit import check_exit
from riskdesk.checks.liveness import check_liveness
from riskdesk.checks.oracle import check_oracle
from riskdesk.checks.report import SEVERITIES
from riskdesk.checks.supply import check_supply
from riskdesk.domain.health import (
    health_factor,
    liquidation_price,
    price_drop_to_liquidation,
)
from riskdesk.domain.models import Market, Position
from riskdesk.domain.ports import Notifier
from riskdesk.guard import Mandate, Move, load_alerts
from riskdesk.live import LiveSource
from riskdesk.mcp_server import Catalogue, Desk
from riskdesk.mcp_server import check_move as guard_check_move
from riskdesk.mcp_server import serve as serve_mcp
from riskdesk.report import MarketReport
from riskdesk.report import approve as approve_report
from riskdesk.report import build as build_report
from riskdesk.report import json_schema as report_json_schema
from riskdesk.report import why_not_publishable
from riskdesk.schema.market_config import (
    FeedHistory,
)
from riskdesk.schema.market_config import Market as MarketConfig
from riskdesk.schema.market_config import (
    MarketQuote,
    TokenBacking,
    TokenControl,
    TokenSupply,
    Vault,
    VaultV2,
    dumps,
    json_schema,
)
from riskdesk.site import build_site
from riskdesk.stress.scenario import STANDARD as STANDARD_SCENARIOS
from riskdesk.stress.scenario import Scenario, built_in
from riskdesk.stress.scenario import load as load_scenario
from riskdesk.stress.session import stress_market
from riskdesk.verification import sentence as verification_sentence
from riskdesk.verification import verify_reports
from riskdesk.verify import plan as plan_verification
from riskdesk.verify import verify as verify_documents


def _decimal(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from exc


def _fmt(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f")


def cmd_health(args: argparse.Namespace, settings: Settings) -> int:
    market = Market("cli", "collateral", "loan", lltv=args.lltv, price=args.price)
    position = Position("cli", collateral=args.collateral, debt=args.debt)
    print(
        json.dumps(
            {
                "health_factor": _fmt(health_factor(position, market)),
                "liquidation_price": _fmt(liquidation_price(position, market)),
                "price_drop_to_liquidation": _fmt(price_drop_to_liquidation(position, market)),
            }
        )
    )
    return 0


def cmd_feed(args: argparse.Namespace, settings: Settings) -> int:
    rpc_url = args.rpc or settings.rpc_url
    if not rpc_url:
        print("error: set RISKDESK_RPC_URL or pass --rpc", file=sys.stderr)
        return 2
    notifiers: list[Notifier] = []
    if settings.outbox_path:
        notifiers.append(OutboxNotifier(settings.outbox_path))
    if settings.webhook_url:
        notifiers.append(WebhookNotifier(settings.webhook_url))
    store = SqliteFindingStore(settings.db_path)
    try:
        reading, findings = check_feed(
            args.feed,
            ChainlinkFeed(JsonRpc(rpc_url)),
            store,
            notifiers,
            SystemClock(),
            timedelta(seconds=args.max_age),
        )
    except RpcError as exc:
        print(f"error: cannot read feed {args.feed}: {exc}", file=sys.stderr)
        return 3
    finally:
        store.close()
    print(
        json.dumps(
            {
                "feed": reading.source,
                "answer": _fmt(reading.answer),
                "updated_at": reading.updated_at.isoformat(),
                "round_id": reading.round_id,
                "findings": [to_json(f) for f in findings],
            }
        )
    )
    return 1 if findings else 0


def cmd_findings(args: argparse.Namespace, settings: Settings) -> int:
    store = SqliteFindingStore(settings.db_path)
    try:
        for finding in store.recent(args.limit):
            print(json.dumps(to_json(finding)))
    finally:
        store.close()
    return 0


def _chain_rpc(args: argparse.Namespace, settings: Settings) -> JsonRpc | None:
    url = args.rpc or settings.rpc_for(args.chain_id)
    if not url:
        print(
            f"error: set RISKDESK_RPC_URL_{args.chain_id} or RISKDESK_RPC_URL, or pass --rpc",
            file=sys.stderr,
        )
        return None
    if settings.rpc_pace > 0:  # a metered node: wait between requests, and after a refusal
        return JsonRpc(
            url,
            timeout=60,
            min_interval=settings.rpc_pace,
            backoff=(1, 3, 9, 20, 40, 60),
        )
    return JsonRpc(url, timeout=30)


def _read_one(args: argparse.Namespace, settings: Settings, what: str) -> int:
    rpc = _chain_rpc(args, settings)
    if rpc is None:
        return 2
    source: JsonRpc | RecordingRpc = RecordingRpc(rpc) if args.record else rpc
    try:
        reader = morpho_at(source, args.chain_id, args.block)
        document = reader.market(args.target) if what == "market" else reader.vault(args.target)
    except (RpcError, LookupError, ValueError) as exc:
        print(f"error: cannot read {what} {args.target}: {exc}", file=sys.stderr)
        return 3
    if isinstance(source, RecordingRpc):
        source.save(
            Path(args.record),
            chain_id=args.chain_id,
            block=reader.evm.block,
            kind=what,
            target=args.target,
        )
    sys.stdout.write(dumps(document))
    print(f"block {reader.evm.block}, {reader.evm.requests} RPC requests", file=sys.stderr)
    return 0


def cmd_market(args: argparse.Namespace, settings: Settings) -> int:
    return _read_one(args, settings, "market")


def cmd_vault(args: argparse.Namespace, settings: Settings) -> int:
    return _read_one(args, settings, "vault")


def cmd_watch(args: argparse.Namespace, settings: Settings) -> int:
    """Keep each report as a snapshot and alert on what changed; exit 1 when an alert went out."""
    now = datetime.fromisoformat(args.at) if args.at else datetime.now(UTC)
    notifiers: list[Notifier] = []
    if settings.outbox_path:
        notifiers.append(OutboxNotifier(settings.outbox_path))
    if settings.webhook_url:
        notifiers.append(WebhookNotifier(settings.webhook_url))
    try:
        result = watch.run(
            [Path(path) for path in args.reports],
            watch.SnapshotStore(args.snapshots),
            notifiers,
            now,
            floor=args.min_severity,
            move_fraction=args.move,
        )
    # A run that stops must say so: silence would read as "no change".
    except Exception as exc:  # noqa: BLE001
        print(f"error: the change watch did not finish: {exc}", file=sys.stderr)
        for notifier in notifiers:
            notifier.send([watch.failure(str(exc), now)])
        return 3
    print(json.dumps(result.to_json(), indent=2))
    for alert in result.alerts:
        print(f"{alert.severity}: {alert.rule}: {alert.message}", file=sys.stderr)
        if args.issues:
            title, body = watch.issue_text(alert, args.snapshots_url or "")
            Path(args.issues).mkdir(parents=True, exist_ok=True)
            (Path(args.issues) / f"{alert.id}.md").write_text(f"{title}\n{body}")
    return 1 if result.alerts else 0


def cmd_verify(args: argparse.Namespace, settings: Settings) -> int:
    """Re-execute the evidence in each document; exit 1 on a difference, 3 on a failed read."""
    documents: dict[str, object] = {}
    for path in args.documents:
        try:
            documents[path] = json.loads(Path(path).read_text())
        except (OSError, ValueError) as exc:
            print(f"error: {path} is not a JSON document: {exc}", file=sys.stderr)
            return 2
    todo = plan_verification(documents)
    if args.calls:
        for call in todo.calls:
            row = {
                "chain_id": call.chain_id,
                "block": call.block,
                "method": call.method,
                "target": call.address,
                "call": call.call,
                "args": list(call.args),
                "calldata": call.calldata,
                "pointer": call.pointer,
            }
            print(json.dumps(row))
        return 0
    clients: dict[int, JsonRpc | None] = {}

    def rpc_for(chain_id: int) -> JsonRpc | None:
        if chain_id not in clients:
            url = args.rpc or settings.rpc_for(chain_id)
            clients[chain_id] = (
                JsonRpc(
                    url,
                    timeout=60,
                    min_interval=args.pace,
                    backoff=(1, 3, 9, 20, 40, 60),
                )
                if url
                else None
            )
        return clients[chain_id]

    result = verify_documents(todo, rpc_for)
    print(json.dumps(result.to_json(), indent=2))
    for kind, rows in (
        ("mismatch", result.mismatched),
        ("inconsistent value", todo.inconsistent),
        ("failed", result.failed[:20]),
    ):
        for found in rows:
            where = f"{found.call} on {found.address}"
            print(f"{kind}: {found.pointer}: {where}: {found.detail}", file=sys.stderr)
    if len(result.failed) > 20:
        print(f"failed: and {len(result.failed) - 20} more reads", file=sys.stderr)
    return result.exit_code


def cmd_schema(args: argparse.Namespace, settings: Settings) -> int:
    sys.stdout.write(json_schema())
    return 0


def cmd_check_oracle(args: argparse.Namespace, settings: Settings) -> int:
    """Classify the oracle of each market document; exit 1 if a finding reaches --fail-on."""
    threshold = SEVERITIES.index(args.fail_on)
    failed = False
    for path in args.documents:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} is not a market configuration document: {exc}",
                file=sys.stderr,
            )
            return 3
        report = check_oracle(market)
        sys.stdout.write(dumps(report))
        failed |= any(SEVERITIES.index(f.severity) >= threshold for f in report.findings)
    return 1 if failed else 0


def _history_path(root: Path, chain_id: int, feed: str) -> Path:
    return root / str(chain_id) / f"feed-{feed.lower()}.json"


def cmd_feed_history(args: argparse.Namespace, settings: Settings) -> int:
    """Read each feed's update history once; with --out, a feed already there is not re-read."""
    feeds = [feed.lower() for feed in args.feeds]
    for path in args.market or []:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} is not a market configuration document: {exc}",
                file=sys.stderr,
            )
            return 3
        if market.chain_id != args.chain_id:
            print(
                f"error: {path} is on chain {market.chain_id}, not {args.chain_id}",
                file=sys.stderr,
            )
            return 3
        feeds += [feed.address for feed in market.oracle.feeds]
    feeds = list(dict.fromkeys(feeds))
    if not feeds:
        print("error: name a feed address or pass --market", file=sys.stderr)
        return 3
    out = Path(args.out) if args.out else None
    if out is None and len(feeds) != 1:
        print("error: pass --out to read more than one feed", file=sys.stderr)
        return 3
    todo = []
    for feed in feeds:
        target = _history_path(out, args.chain_id, feed) if out else None
        if target and target.exists() and not args.refresh:
            print(f"{feed}: cached at {target}", file=sys.stderr)
        else:
            todo.append((feed, target))
    if not todo:
        return 0
    rpc = _chain_rpc(args, settings)
    if rpc is None:
        return 2
    try:
        evm = open_chain(rpc, args.chain_id, args.block)
        for feed, target in todo:
            before = evm.requests
            document = read_feed_history(evm, feed, args.days * DAY)
            if target:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(dumps(document))
            else:
                sys.stdout.write(dumps(document))
            count = len(document.rounds.value or [])
            print(
                f"{feed}: {count} rounds at block {evm.block}, {evm.requests - before} RPC requests",
                file=sys.stderr,
            )
    except (RpcError, ValueError) as exc:
        print(f"error: cannot read feed history: {exc}", file=sys.stderr)
        return 3
    return 0


def cmd_check_liveness(args: argparse.Namespace, settings: Settings) -> int:
    """Check each market's feeds against their cached histories; exit 1 at --fail-on."""
    threshold = SEVERITIES.index(args.fail_on)
    root = Path(args.histories)
    failed = False
    for path in args.documents:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
            histories = {}
            for feed in market.oracle.feeds:
                cached = _history_path(root, market.chain_id, feed.address)
                if cached.exists():
                    histories[feed.address] = FeedHistory.model_validate_json(cached.read_text())
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} or one of its feed histories is unreadable: {exc}",
                file=sys.stderr,
            )
            return 3
        report = check_liveness(market, histories)
        sys.stdout.write(dumps(report))
        failed |= any(SEVERITIES.index(f.severity) >= threshold for f in report.findings)
    return 1 if failed else 0


def _token_path(root: Path, chain_id: int, prefix: str, token: str) -> Path:
    return root / str(chain_id) / f"{prefix}-{token.lower()}.json"


def _read_tokens(
    args: argparse.Namespace,
    settings: Settings,
    prefix: str,
    what: str,
    read: Callable[[EvmReader, str], tuple[BaseModel, str]],
) -> int:
    """Read one document per token, once; with --out, a token already there is not re-read.

    ``read`` returns the document and a few words on what it holds, for the progress line.
    """
    tokens = [token.lower() for token in args.tokens]
    for path in args.market or []:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} is not a market configuration document: {exc}",
                file=sys.stderr,
            )
            return 3
        if market.chain_id != args.chain_id:
            print(
                f"error: {path} is on chain {market.chain_id}, not {args.chain_id}",
                file=sys.stderr,
            )
            return 3
        tokens.append(market.collateral_token.address)
    tokens = list(dict.fromkeys(tokens))
    if not tokens:
        print("error: name a token address or pass --market", file=sys.stderr)
        return 3
    out = Path(args.out) if args.out else None
    if out is None and len(tokens) != 1:
        print("error: pass --out to read more than one token", file=sys.stderr)
        return 3
    todo = []
    for token in tokens:
        target = _token_path(out, args.chain_id, prefix, token) if out else None
        if target and target.exists() and not args.refresh:
            print(f"{token}: cached at {target}", file=sys.stderr)
        else:
            todo.append((token, target))
    if not todo:
        return 0
    rpc = _chain_rpc(args, settings)
    if rpc is None:
        return 2
    try:
        evm = open_chain(rpc, args.chain_id, args.block)
        for token, target in todo:
            before = evm.requests
            document, holds = read(evm, token)
            if target:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(dumps(document))
            else:
                sys.stdout.write(dumps(document))
            print(
                f"{token}: {holds} at block {evm.block}, {evm.requests - before} RPC requests",
                file=sys.stderr,
            )
    except (RpcError, ValueError) as exc:
        print(f"error: cannot read {what}: {exc}", file=sys.stderr)
        return 3
    return 0


def _check_tokens(
    args: argparse.Namespace,
    prefix: str,
    model: type[BaseModel],
    check: Callable[[MarketConfig, Any], Any],
) -> int:
    """Check each market's collateral token against its cached document; exit 1 at --fail-on."""
    threshold = SEVERITIES.index(args.fail_on)
    root = Path(args.cache)
    failed = False
    for path in args.documents:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
            cached = _token_path(root, market.chain_id, prefix, market.collateral_token.address)
            document = model.model_validate_json(cached.read_text()) if cached.exists() else None
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} or its {prefix} document is unreadable: {exc}",
                file=sys.stderr,
            )
            return 3
        report = check(market, document)
        sys.stdout.write(dumps(report))
        failed |= any(SEVERITIES.index(f.severity) >= threshold for f in report.findings)
    return 1 if failed else 0


def cmd_token_control(args: argparse.Namespace, settings: Settings) -> int:
    def read(evm: EvmReader, token: str) -> tuple[BaseModel, str]:
        document = ControlReader(evm).token(token, role_events=args.role_events)
        return document, f"{len(document.controllers)} controllers"

    return _read_tokens(args, settings, "token", "token control", read)


def cmd_check_control(args: argparse.Namespace, settings: Settings) -> int:
    return _check_tokens(args, "token", TokenControl, check_control)


def cmd_token_backing(args: argparse.Namespace, settings: Settings) -> int:
    def read(evm: EvmReader, token: str) -> tuple[BaseModel, str]:
        document = BackingReader(evm).token(token)
        return document, f"{len(document.layers)} layers"

    return _read_tokens(args, settings, "backing", "token backing", read)


def cmd_check_backing(args: argparse.Namespace, settings: Settings) -> int:
    return _check_tokens(args, "backing", TokenBacking, check_backing)


def cmd_token_supply(args: argparse.Namespace, settings: Settings) -> int:
    def read(evm: EvmReader, token: str) -> tuple[BaseModel, str]:
        document = read_token_supply(evm, token, args.hours * 3_600)
        return document, f"{document.mints.count} mints, {document.burns.count} burns"

    return _read_tokens(args, settings, "supply", "token supply", read)


def cmd_check_supply(args: argparse.Namespace, settings: Settings) -> int:
    """Check each market's collateral supply; control and backing caches are optional."""
    threshold = SEVERITIES.index(args.fail_on)
    failed = False
    for path in args.documents:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
            token = market.collateral_token.address
            loaded: list[Any] = []
            for root, prefix, model in (
                (args.cache, "supply", TokenSupply),
                (args.controls, "token", TokenControl),
                (args.backings, "backing", TokenBacking),
            ):
                cached = _token_path(Path(root), market.chain_id, prefix, token) if root else None
                loaded.append(
                    model.model_validate_json(cached.read_text())
                    if cached and cached.exists()
                    else None
                )
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} or one of its token documents is unreadable: {exc}",
                file=sys.stderr,
            )
            return 3
        report = check_supply(market, *loaded)
        sys.stdout.write(dumps(report))
        failed |= any(SEVERITIES.index(f.severity) >= threshold for f in report.findings)
    return 1 if failed else 0


def _quote_path(root: Path, chain_id: int, market_id: str) -> Path:
    return root / str(chain_id) / f"quote-{market_id.lower()}.json"


def cmd_market_quote(args: argparse.Namespace, settings: Settings) -> int:
    """Quote the sale of each market's collateral once; with --out, cached quotes are kept."""
    markets = [market_id.lower() for market_id in args.markets]
    for path in args.market or []:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
        except (OSError, ValueError) as exc:
            print(
                f"error: {path} is not a market configuration document: {exc}",
                file=sys.stderr,
            )
            return 3
        if market.chain_id != args.chain_id:
            print(
                f"error: {path} is on chain {market.chain_id}, not {args.chain_id}",
                file=sys.stderr,
            )
            return 3
        markets.append(market.market_id)
    markets = list(dict.fromkeys(markets))
    if not markets:
        print("error: name a market id or pass --market", file=sys.stderr)
        return 3
    out = Path(args.out) if args.out else None
    if out is None and len(markets) != 1:
        print("error: pass --out to quote more than one market", file=sys.stderr)
        return 3
    todo = []
    for market_id in markets:
        target = _quote_path(out, args.chain_id, market_id) if out else None
        if target and target.exists() and not args.refresh:
            print(f"{market_id}: cached at {target}", file=sys.stderr)
        else:
            todo.append((market_id, target))
    if not todo:
        return 0
    rpc = _chain_rpc(args, settings)
    if rpc is None:
        return 2
    try:
        evm = open_chain(rpc, args.chain_id, args.block)
        for market_id, target in todo:
            before = evm.requests
            document = read_market_quote(evm, market_id)
            if target:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(dumps(document))
            else:
                sys.stdout.write(dumps(document))
            quoted = sum(1 for quote in document.quotes if quote.amount_out is not None)
            print(
                f"{market_id}: {len(document.pools)} pools, {quoted} of {len(document.quotes)} "
                f"sales quoted at block {evm.block}, {evm.requests - before} RPC requests",
                file=sys.stderr,
            )
    except (RpcError, ValueError, LookupError) as exc:
        print(f"error: cannot read the sale quote: {exc}", file=sys.stderr)
        return 3
    return 0


def cmd_check_exit(args: argparse.Namespace, settings: Settings) -> int:
    """Check each market's exit; --vaults adds every vault document of a scan directory."""
    threshold = SEVERITIES.index(args.fail_on)
    failed = False
    try:
        vaults: list[Vault | VaultV2] = []
        for path in (sorted(Path(args.vaults).glob("*/vault-*.json")) if args.vaults else []):
            text = path.read_text()
            model = VaultV2 if json.loads(text).get("kind") == "morpho_vault_v2" else Vault
            vaults.append(model.model_validate_json(text))
    except (OSError, ValueError) as exc:
        print(
            f"error: a vault document under {args.vaults} is unreadable: {exc}",
            file=sys.stderr,
        )
        return 3
    for path in args.documents:
        try:
            market = MarketConfig.model_validate_json(Path(path).read_text())
            cached = (
                _quote_path(Path(args.quotes), market.chain_id, market.market_id)
                if args.quotes
                else None
            )
            quote = (
                MarketQuote.model_validate_json(cached.read_text())
                if cached and cached.exists()
                else None
            )
        except (OSError, ValueError) as exc:
            print(f"error: {path} or its sale quote is unreadable: {exc}", file=sys.stderr)
            return 3
        report = check_exit(market, vaults, quote=quote)
        sys.stdout.write(dumps(report))
        failed |= any(SEVERITIES.index(f.severity) >= threshold for f in report.findings)
    return 1 if failed else 0


def _scenarios(names: list[str] | None) -> list[Scenario]:
    """Built-in scenarios by name, files by path; with no name, the four standard ones."""
    known = {scenario.name: scenario for scenario in built_in()}
    if not names:
        return [known[name] for name in STANDARD_SCENARIOS]
    return [known[name] if name in known else load_scenario(Path(name)) for name in names]


def cmd_stress(args: argparse.Namespace, settings: Settings) -> int:
    """Replay scenarios on a local fork of one market; write one result per scenario."""
    try:
        scenarios = _scenarios(args.scenario)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read a scenario: {exc}", file=sys.stderr)
        return 3
    upstream: JsonRpc | RecordingRpc | ReplayRpc
    if args.replay:
        try:
            upstream = ReplayRpc.load(Path(args.replay))
        except (OSError, ValueError, KeyError) as exc:
            print(f"error: {args.replay} is not a recording: {exc}", file=sys.stderr)
            return 3
    else:
        url = args.rpc or settings.rpc_for(args.chain_id)
        if not url:
            print(
                f"error: set RISKDESK_RPC_URL_{args.chain_id} to an archive node, pass --rpc, "
                "or pass --replay",
                file=sys.stderr,
            )
            return 2
        live = JsonRpc(url, timeout=60, min_interval=args.pace, backoff=(1, 3, 9, 20, 40, 60))
        upstream = RecordingRpc(live) if args.record else live
    try:
        results, cost = stress_market(
            upstream,
            args.chain_id,
            args.block,
            args.market,
            scenarios,
            vaults=[vault.lower() for vault in args.vault or []],
            anvil=args.anvil,
            engine=args.engine,
            sim=args.sim,
            workers=args.workers,
        )
    except (RpcError, LookupError, ValueError) as exc:
        print(f"error: cannot stress market {args.market}: {exc}", file=sys.stderr)
        return 3
    finally:
        # Kept after a failure too: the next run with --replay shows how far this one got.
        if isinstance(upstream, RecordingRpc):
            upstream.save(Path(args.record), chain_id=args.chain_id, block=args.block)
    out = Path(args.out) / f"{args.chain_id}-{args.block}"
    out.mkdir(parents=True, exist_ok=True)
    for result in results:
        name = result["scenario"]["name"]
        target = out / f"stress-{result['market_id']}-{name}.json"
        target.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
        totals = result["totals"]
        print(
            f"{name}: {totals['liquidations']} liquidations, "
            f"{totals['positions_left_unhealthy']} positions left unhealthy, bad debt "
            f"{totals['bad_debt_total_bps_of_supply']} bps of supply -> {target}"
        )
    print(
        f"{cost['seconds']} s, {cost['requests_for_borrowers']} requests to list borrowers, "
        f"{cost['requests_from_forks']} from the forks",
        file=sys.stderr,
    )
    return 0


def cmd_backtest(args: argparse.Namespace, settings: Settings) -> int:
    """Run every check on the stored backtest documents; write the scoreboard. Offline."""
    root = Path(args.directory)
    try:
        board = scoreboard(root)
    except (OSError, ValueError) as exc:
        print(f"error: cannot run the backtest in {root}: {exc}", file=sys.stderr)
        return 3
    (root / "scoreboard.json").write_text(dump_scoreboard(board))
    if args.page:
        command = f"uv run riskdesk backtest {args.directory} --page {args.page}"
        Path(args.page).write_text(render_scoreboard(board, command))
    result = board["result"]
    print(
        f"{result['incidents_flagged_high']} of {result['incidents']} incidents flagged high; "
        f"{result['healthy_markets_with_high']} of {result['healthy_markets_read']} healthy "
        "markets with a high finding",
        file=sys.stderr,
    )
    return 0


def _instant(text: str | None) -> datetime:
    """``text`` as a UTC instant, or now to the second."""
    if text is None:
        return datetime.now(UTC).replace(microsecond=0)
    instant = datetime.fromisoformat(text)
    return instant if instant.tzinfo else instant.replace(tzinfo=UTC)


def cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    """Run every check on one market's documents; write a draft report. Offline."""
    try:
        report = build_report(Path(args.directory), args.market_id, _instant(args.generated_at))
    except (OSError, ValueError) as exc:
        print(f"error: cannot build the report: {exc}", file=sys.stderr)
        return 3
    text = dumps(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text)
    else:
        sys.stdout.write(text)
    print(
        f"draft report, block {report.block}: severity {report.severity}, "
        f"{len(report.findings)} findings, {len(report.unevaluated)} rules unevaluated",
        file=sys.stderr,
    )
    return 0


def cmd_collect(args: argparse.Namespace, settings: Settings) -> int:
    """Read every document of one market at one block; with --report, write the draft too."""
    rpc = _chain_rpc(args, settings)
    if rpc is None:
        return 2
    return collect_market(rpc, args)


def collect_market(rpc: Rpc, args: argparse.Namespace) -> int:
    try:
        done = collect(rpc, args.chain_id, args.market_id, Path(args.out), args.block)
    except (RpcError, LookupError, ValueError) as exc:
        print(
            f"error: cannot read market {args.market_id}: {exc}\nnothing was written",
            file=sys.stderr,
        )
        return 3
    print(
        f"market {done.market_id} at block {done.block}: {len(done.files)} documents, "
        f"{done.requests} RPC requests, in {done.directory}",
        file=sys.stderr,
    )
    if not args.report:
        return 0
    report = build_report(done.directory, done.market_id, _instant(args.generated_at))
    target = Path(args.report.replace("{block}", str(done.block)))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dumps(report))
    print(
        f"draft report {target}: severity {report.severity}, {len(report.findings)} findings, "
        f"{len(report.unevaluated)} rules unevaluated",
        file=sys.stderr,
    )
    return 0


def cmd_refresh(args: argparse.Namespace, settings: Settings) -> int:
    """Read every stored market again; write a draft report for each beside the others."""
    clients: dict[int, Rpc] = {}

    def rpc_for(chain_id: int) -> Rpc:
        if chain_id not in clients:
            args.chain_id = chain_id
            rpc = _chain_rpc(args, settings)
            if rpc is None:
                raise LookupError(f"no RPC URL for chain {chain_id}")
            clients[chain_id] = rpc
        return clients[chain_id]

    done = refresh(
        rpc_for,
        Path(args.reports),
        Path(args.documents),
        _instant(args.generated_at),
        args.block,
    )
    for path in done.present:
        print(
            f"kept    {path} (a report of this block is already stored)",
            file=sys.stderr,
        )
    for path in done.drafts:
        print(f"draft   {path}", file=sys.stderr)
    for market, reason in done.failures.items():
        print(f"FAILED  {market}: {reason}", file=sys.stderr)
    print(
        f"{len(done.drafts)} drafts written, {len(done.present)} already stored, "
        f"{len(done.failures)} markets not read, {done.requests} RPC requests",
        file=sys.stderr,
    )
    if done.failures:
        return 1 if done.drafts or done.present else 3
    return 0


def _last_approved(path: Path, report: MarketReport) -> MarketReport | None:
    """The newest approved, unchanged report of the same market stored beside ``path``."""
    best: MarketReport | None = None
    for other in path.parent.glob("*.json"):
        if other.resolve() == path.resolve():
            continue
        try:
            candidate = MarketReport.model_validate_json(other.read_text())
        except (OSError, ValueError):
            continue
        if (candidate.chain_id, candidate.market_id) != (
            report.chain_id,
            report.market_id,
        ):
            continue
        if why_not_publishable(candidate) is not None or candidate.block >= report.block:
            continue
        if best is None or candidate.block > best.block:
            best = candidate
    return best


def what_changed(path: Path, report: MarketReport) -> list[str]:
    """What a reviewer must know before approving: the changes since the last approved report."""
    name = f"{report.collateral} / {report.loan}, block {report.block}"
    before = _last_approved(path, report)
    if before is None:
        return [f"{path}: {name}: first report of this market, nothing to compare with"]
    alerts = watch.compare(json.loads(dumps(before)), json.loads(dumps(report)))
    if not alerts:
        return [f"{path}: {name}: no change since the approved report of block {before.block}"]
    lines = [f"{path}: {name}: {len(alerts)} changes since block {before.block}"]
    lines += [f"  [{alert.severity}] {alert.rule}: {alert.message}" for alert in alerts]
    return lines


def cmd_approve(args: argparse.Namespace, settings: Settings) -> int:
    """Show what changed in each report, then record a person's approval in the file itself."""
    loaded: list[tuple[Path, MarketReport]] = []
    for name in args.reports:
        try:
            loaded.append((Path(name), MarketReport.model_validate_json(Path(name).read_text())))
        except (OSError, ValueError) as exc:
            print(f"error: cannot approve {name}: {exc}", file=sys.stderr)
            return 3
    for path, report in loaded:
        print("\n".join(what_changed(path, report)))
    if args.dry_run:
        print(f"{len(loaded)} reports shown, none approved (--dry-run)", file=sys.stderr)
        return 0
    if not args.reviewer:
        print("error: --reviewer is required to approve", file=sys.stderr)
        return 3
    try:
        done = [
            (path, approve_report(report, args.reviewer, _instant(args.at), args.note))
            for path, report in loaded
        ]
    except ValueError as exc:
        print(f"error: cannot approve: {exc}", file=sys.stderr)
        return 3
    for path, approved in done:
        path.write_text(dumps(approved))
        assert approved.approval is not None
        print(f"{path}: approved by {approved.approval.reviewer}", file=sys.stderr)
    return 0


def _runtime(
    settings: Settings, provider: ModelProvider, agent: str, fixed: datetime | None
) -> Runtime:
    return Runtime(
        agent=agent,
        provider=provider,
        clock=(lambda: fixed) if fixed else (lambda: datetime.now(UTC).replace(microsecond=0)),
        secrets=settings.secrets,
        audit_path=settings.audit_path,
    )


def cmd_explain(args: argparse.Namespace, settings: Settings) -> int:
    """Ask the analyst model to word each report's findings; keep only what holds."""
    if not settings.model_api_key:
        print("error: set RISKDESK_MODEL_API_KEY (or OPENAI_API_KEY)", file=sys.stderr)
        return 2
    runtime = _runtime(settings, OpenAIResponses(settings.model_api_key), AGENT, None)
    dropped = 0
    for path in args.reports:
        try:
            report = MarketReport.model_validate_json(Path(path).read_text())
            bare = report.model_copy(update={"explanation": None})
            outcome = explain(
                bare.model_dump(mode="json"),
                runtime,
                args.model or settings.analyst_model,
            )
        except (OSError, ValueError, ModelError, ToolRefused, TripwireHit) as exc:
            print(f"error: cannot explain {path}: {exc}", file=sys.stderr)
            return 3
        cost = f", {outcome.cost_usd} USD" if outcome.cost_usd else ""
        used = f"{outcome.input_tokens} tokens in, {outcome.output_tokens} out{cost}"
        if outcome.explanation is None:
            dropped += 1
            last = outcome.rejected[-1][:3] if outcome.rejected else []
            print(
                f"{path}: no explanation kept ({used}): {'; '.join(last)}",
                file=sys.stderr,
            )
            continue
        explained = bare.model_copy(
            update={
                "explanation": outcome.explanation,
                "status": "draft",
                "approval": None,
            }
        )
        Path(path).write_text(dumps(explained))
        was = " It was approved: it is a draft again." if report.status == "approved" else ""
        attempts = outcome.explanation.provenance.attempts
        print(f"{path}: explained in {attempts} attempt(s), {used}.{was}", file=sys.stderr)
    return 1 if dropped else 0


def cmd_eval_analyst(args: argparse.Namespace, settings: Settings) -> int:
    """Run the analyst on the fixed eval cases and write the results. Exit 1 on a miss."""
    cases_path = Path(args.cases)
    provider: ModelProvider
    recorder: RecordingProvider | None = None
    try:
        if args.replay:
            provider = ReplayProvider.load(Path(args.replay))
        elif not settings.model_api_key:
            print("error: set RISKDESK_MODEL_API_KEY (or OPENAI_API_KEY)", file=sys.stderr)
            return 2
        else:
            provider = recorder = RecordingProvider(OpenAIResponses(settings.model_api_key))
        at = _instant(args.generated_at)
        results = run_eval(
            load_cases(cases_path),
            cases_path.parent,
            _runtime(settings, provider, AGENT, at),
            args.model or settings.analyst_model,
            _runtime(settings, provider, "grader", at),
            args.grader or settings.grader_model,
            at,
        )
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: cannot run the eval: {exc}", file=sys.stderr)
        return 3
    Path(args.out).write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    if recorder is not None and args.record:
        recorder.save(Path(args.record), generated_at=at.isoformat())
    print(json.dumps(results["metrics"], indent=1), file=sys.stderr)
    missed = misses(results)
    for miss in missed:
        print(f"target missed: {miss}", file=sys.stderr)
    return 1 if missed else 0


def cmd_verify_reports(args: argparse.Namespace, settings: Settings) -> int:
    """Re-execute every read of every approved report; keep one record per report."""
    clients: dict[int, JsonRpc | None] = {}

    def rpc_for(chain_id: int) -> JsonRpc | None:
        if chain_id not in clients:
            url = args.rpc or settings.rpc_for(chain_id)
            clients[chain_id] = (
                JsonRpc(
                    url,
                    timeout=60,
                    min_interval=args.pace,
                    backoff=(1, 3, 9, 20, 40, 60),
                )
                if url
                else None
            )
        return clients[chain_id]

    return verify_stored_reports(args, rpc_for)


def verify_stored_reports(args: argparse.Namespace, rpc_for: Callable[[int], Rpc | None]) -> int:
    try:
        records = verify_reports(Path(args.reports), Path(args.out), rpc_for, _instant(args.at))
    except (OSError, ValueError) as exc:
        print(f"error: cannot verify the reports: {exc}", file=sys.stderr)
        return 2
    for record in records:
        where = f"{record['chain_id']}/{record['market_id']}/{record['block']}"
        print(
            f"{record['result']:<12} {where}: {verification_sentence(record)}",
            file=sys.stderr,
        )
        for detail in record["details"]:
            print(f"    {detail}", file=sys.stderr)
    results = {record["result"] for record in records}
    if "different" in results:
        return 1
    return 3 if "not_verified" in results else 0


def cmd_site(args: argparse.Namespace, settings: Settings) -> int:
    """Write the static site and JSON tree for the approved reports. Offline."""
    try:
        built = build_site(
            Path(args.reports),
            Path(args.out),
            _instant(args.generated_at),
            Path(args.scoreboard) if args.scoreboard else None,
            Path(args.verification) if args.verification else None,
        )
    except (OSError, ValueError) as exc:
        print(f"error: cannot build the site: {exc}", file=sys.stderr)
        return 3
    for path, reason in built.skipped.items():
        print(f"not published: {path}: {reason}", file=sys.stderr)
    print(
        f"{built.out}: {built.markets} markets from {built.reports} approved reports, "
        f"{len(built.pages)} pages and {len(built.json_files)} JSON files; "
        f"{len(built.skipped)} report files not published",
        file=sys.stderr,
    )
    return 0


def cmd_mcp(args: argparse.Namespace, settings: Settings) -> int:
    """Serve the approved reports to an MCP client; read the chain live when a URL is set."""
    try:
        catalogue, skipped = Catalogue.load(Path(args.reports))
    except (OSError, ValueError) as exc:
        print(f"error: cannot read the reports: {exc}", file=sys.stderr)
        return 3
    for path, reason in skipped.items():
        print(f"not served: {path}: {reason}", file=sys.stderr)
    live = None if args.offline else live_source(settings)
    try:
        mandate = (
            Mandate.model_validate_json(Path(args.mandate).read_text()) if args.mandate else None
        )
        alerts = load_alerts(Path(args.alerts).read_text().splitlines()) if args.alerts else []
    except (OSError, ValueError) as exc:
        print(f"error: cannot read the mandate or the alerts: {exc}", file=sys.stderr)
        return 3
    chains = sorted({entry.report.chain_id for entry in catalogue.latest()} | {1, 8453})
    reachable = [c for c in chains if live is not None and live.available(c)]
    print(
        f"serving {len(catalogue.latest())} markets from {args.reports} on standard input "
        "and output; "
        + (
            f"live reads on chains {', '.join(map(str, reachable))}"
            if reachable
            else "no RPC URL: stored reports only"
        ),
        file=sys.stderr,
    )
    print(
        f"check_move mandate: {args.mandate or 'the strict defaults'} "
        f"(sha256 {(mandate or Mandate()).digest()}); {len(alerts)} alerts",
        file=sys.stderr,
    )
    serve_mcp(Desk(catalogue, live, mandate=mandate, alerts=alerts), sys.stdin, sys.stdout)
    return 0


def cmd_simulate_move(args: argparse.Namespace, settings: Settings) -> int:
    """Make a deposit on a fork, apply stress scenarios; with --mandate, judge the result."""
    from riskdesk.guard import simulation_checks
    from riskdesk.stress.move import Fresh, simulate_move

    try:
        scenarios = _scenarios(args.scenario)
        mandate = (
            Mandate.model_validate_json(Path(args.mandate).read_text()) if args.mandate else None
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    if args.recording:
        if args.block is None:
            print("error: --recording needs --block", file=sys.stderr)
            return 3
        upstream: Rpc = Fresh(ReplayRpc.load(Path(args.recording)))
        block = args.block
    else:
        rpc = _chain_rpc(args, settings)
        if rpc is None:
            return 2
        upstream = rpc
        block = args.block or int(str(rpc.call("eth_blockNumber", [])), 16)
    try:
        simulation = simulate_move(
            upstream,
            args.chain_id,
            block,
            args.market,
            int(args.amount),
            scenarios,
            engine=args.engine,
            sim=args.sim,
        )
    except (RpcError, LookupError, ValueError) as exc:
        print(f"error: the simulation did not run: {exc}", file=sys.stderr)
        return 3
    output: dict[str, object] = {"simulation": simulation}
    status = 0
    if mandate is not None:
        checks = simulation_checks(simulation, mandate)
        verdict = max((c.verdict for c in checks), key=VERDICT_ORDER.index, default="go")
        output |= {
            "verdict": verdict,
            "mandate_sha256": mandate.digest(),
            "checks": [c.to_json() for c in checks],
        }
        status = VERDICT_STATUS[verdict]
        for check in checks:
            if check.verdict != "go":
                print(
                    f"{check.verdict:<5} {check.check}: {check.message}",
                    file=sys.stderr,
                )
        print(f"verdict: {verdict}", file=sys.stderr)
    print(json.dumps(output, indent=2))
    print(
        f"{len(scenarios)} scenarios on {args.engine} at block {block} in "
        f"{simulation['seconds']} s",
        file=sys.stderr,
    )
    return status


def cmd_backtest_guard(args: argparse.Namespace, settings: Settings) -> int:
    """Ask the guard about a deposit into every backtest market; write the dated result."""
    from riskdesk import guard_backtest

    root = Path(args.directory)
    try:
        mandate = Mandate.model_validate_json(Path(args.mandate).read_text())
        result = guard_backtest.run(root, mandate, _instant(args.generated_at))
    except (OSError, ValueError) as exc:
        print(f"error: cannot run the guard backtest: {exc}", file=sys.stderr)
        return 3
    (root / "guard.json").write_text(guard_backtest.dumps(result))
    if args.page:
        command = (
            f"uv run riskdesk backtest-guard {args.directory} --mandate {args.mandate} "
            f"--generated-at {result['generated_at']} --page {args.page}"
        )
        Path(args.page).write_text(guard_backtest.render(result, command))
    r = result["result"]
    print(
        f"stopped {r['incidents_stopped']} of {r['incidents']} incidents; false alarms "
        f"{r['healthy_stopped']} of {r['healthy_markets_read']}; stop rule: "
        f"{r['stop_rule_verdict']}",
        file=sys.stderr,
    )
    return 0


def cmd_queued(args: argparse.Namespace, settings: Settings) -> int:
    """Find a vault's queued changes, run each on a fork, and alert with its effect."""
    from riskdesk.queued import queued_changes, render
    from riskdesk.stress.fork import Fork
    from riskdesk.stress.relay import Relay
    from riskdesk.stress.revm_fork import RevmFork

    upstream: JsonRpc | RecordingRpc | ReplayRpc
    if args.replay:
        try:
            upstream = ReplayRpc.load(Path(args.replay))
        except (OSError, ValueError, KeyError) as exc:
            print(f"error: {args.replay} is not a recording: {exc}", file=sys.stderr)
            return 3
        if args.block is None:
            print("error: --replay needs --block", file=sys.stderr)
            return 3
    else:
        url = args.rpc or settings.rpc_for(args.chain_id)
        if not url:
            print(
                f"error: set RISKDESK_RPC_URL_{args.chain_id} to an archive node, pass --rpc, "
                "or pass --replay",
                file=sys.stderr,
            )
            return 2
        live = JsonRpc(url, timeout=60, min_interval=args.pace, backoff=(1, 3, 9, 20, 40, 60))
        upstream = RecordingRpc(live) if args.record else live
    block = args.block or int(str(upstream.call("eth_blockNumber", [])), 16)
    catalogue, _ = Catalogue.load(Path(args.reports))

    def market_report(market_id: str) -> dict[str, Any] | None:
        blocks = catalogue.blocks(args.chain_id, market_id)
        return catalogue.get(args.chain_id, market_id, None).data if blocks else None

    try:
        with Relay(upstream) as relay:

            def open_fork() -> Any:
                if args.engine == "revm":
                    return RevmFork(relay.url, block, args.chain_id, args.sim)
                return Fork(relay.url, block, args.anvil)

            result = queued_changes(
                upstream,
                args.chain_id,
                block,
                args.vault,
                open_fork,
                args.engine,
                market_report=market_report,
                scan_blocks=args.scan_blocks,
            )
    except (RpcError, LookupError, ValueError) as exc:
        print(
            f"error: cannot read the queued changes of {args.vault}: {exc}",
            file=sys.stderr,
        )
        return 3
    finally:
        if isinstance(upstream, RecordingRpc):
            upstream.save(
                Path(args.record),
                chain_id=args.chain_id,
                block=block,
                kind="queued",
                target=args.vault.lower(),
            )
    if args.markdown:
        Path(args.markdown).write_text(render(result))
    if args.outbox:
        with Path(args.outbox).open("a") as outbox:
            outbox.writelines(
                json.dumps(alert.to_json(), sort_keys=True) + "\n" for alert in result.alerts
            )
    print(json.dumps(result.to_json(), indent=2))
    print(
        f"{len(result.queued)} queued changes, {len(result.alerts)} alerts, "
        f"{len(result.not_simulated)} not simulated, at block {block}",
        file=sys.stderr,
    )
    return 1 if result.alerts else 0


VERDICT_ORDER = ("go", "ask", "stop")
#: Exit status of check-move, by verdict.
VERDICT_STATUS = {"go": 0, "ask": 1, "stop": 2}


def cmd_check_move(args: argparse.Namespace, settings: Settings) -> int:
    """Check one deposit or borrow against a mandate; exit 0 go, 1 ask, 2 stop."""
    try:
        catalogue, _ = Catalogue.load(Path(args.reports))
        mandate = Mandate.model_validate_json(Path(args.mandate).read_text())
        alerts = load_alerts(Path(args.alerts).read_text().splitlines()) if args.alerts else []
        move = Move(
            chain_id=args.chain_id,
            action=args.action,
            market_id=args.market,
            vault=args.vault,
            amount=int(args.amount),
            collateral=int(args.collateral),
            debt=int(args.debt),
        )
    except (OSError, ValueError) as exc:
        print(f"error: cannot check the move: {exc}", file=sys.stderr)
        return 3
    live = None if args.offline else live_source(settings)
    now = _instant(args.at)
    desk = Desk(catalogue, live, now=lambda: now, mandate=mandate, alerts=alerts)
    result, _ = guard_check_move(desk, move)
    print(json.dumps(result, indent=2))
    for reason in result["reasons"]:
        print(
            f"{reason['verdict']:<5} {reason['check']}: {reason['message']}",
            file=sys.stderr,
        )
    print(f"verdict: {result['verdict']}", file=sys.stderr)
    return VERDICT_STATUS[result["verdict"]]


def live_source(settings: Settings) -> LiveSource:
    """Live reads through the configured RPC URLs, one client per chain."""
    clients: dict[int, JsonRpc | None] = {}

    def rpc_for(chain_id: int) -> JsonRpc | None:
        if chain_id not in clients:
            url = settings.rpc_for(chain_id)
            clients[chain_id] = (
                None
                if not url
                else (
                    JsonRpc(
                        url,
                        timeout=60,
                        min_interval=settings.rpc_pace,
                        backoff=(1, 3, 9, 20),
                    )
                    if settings.rpc_pace > 0
                    else JsonRpc(url, timeout=30)
                )
            )
        return clients[chain_id]

    return LiveSource(rpc_for)


def cmd_report_schema(args: argparse.Namespace, settings: Settings) -> int:
    sys.stdout.write(report_json_schema())
    return 0


def cmd_scan(args: argparse.Namespace, settings: Settings) -> int:
    """Read the largest listed markets (and vaults) at one block; report the RPC budget.

    The Morpho API lists the candidates; their sizes are read on chain and ranked here.
    """
    rpc = _chain_rpc(args, settings)
    if rpc is None:
        return 2
    api = MorphoApi(settings.morpho_api_url) if settings.morpho_api_url else MorphoApi()
    try:
        reader = morpho_at(rpc, args.chain_id, args.block)
        market_rank = rank_markets(
            reader.evm, reader.morpho, api.listed_markets(args.chain_id), args.markets
        )
        vault_rank = (
            rank_vaults(reader.evm, api.vaults(args.chain_id), args.vaults) if args.vaults else None
        )
    except RpcError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    markets, vaults = market_rank.top, vault_rank.top if vault_rank else []
    discovery = {"markets": market_rank.summary()}
    if vault_rank:
        discovery["vaults"] = vault_rank.summary()
    discovery_requests = reader.evm.requests
    out = Path(args.out) / str(args.chain_id) if args.out else None
    started, failures = time.monotonic(), 0
    items: list[dict[str, object]] = []
    for kind, targets in (("market", markets), ("vault", vaults)):
        for target in targets:
            before = reader.evm.requests
            try:
                document = reader.market(target) if kind == "market" else reader.vault(target)
            except (RpcError, LookupError, ValueError) as exc:
                failures += 1
                items.append({"kind": kind, "id": target, "error": str(exc)})
                continue
            items.append({"kind": kind, "id": target, "requests": reader.evm.requests - before})
            if out:
                out.mkdir(parents=True, exist_ok=True)
                (out / f"{kind}-{target}.json").write_text(dumps(document))
    print(
        json.dumps(
            {
                "chain_id": args.chain_id,
                "block": reader.evm.block,
                "markets": len(markets),
                "vaults": len(vaults),
                "discovery": discovery,
                "failures": failures,
                "discovery_requests": discovery_requests,
                "requests": reader.evm.requests,
                "seconds": round(time.monotonic() - started, 1),
                "items": items,
            },
            indent=2,
        )
    )
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="riskdesk", description=__doc__)
    parser.add_argument("--version", action="version", version=f"riskdesk {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    health = sub.add_parser("health", help="health of one position in an isolated market")
    health.add_argument("--collateral", type=_decimal, required=True)
    health.add_argument("--debt", type=_decimal, required=True)
    health.add_argument(
        "--price", type=_decimal, required=True, help="collateral price in loan units"
    )
    health.add_argument("--lltv", type=_decimal, required=True, help="0.86 for 86%%")
    health.set_defaults(func=cmd_health)

    feed = sub.add_parser(
        "feed",
        help="read a Chainlink-style feed and check it",
        epilog="exit status: 0 no finding, 1 findings recorded, 2 no RPC URL, 3 the read failed",
    )
    feed.add_argument("feed", help="aggregator address")
    feed.add_argument("--rpc", help="JSON-RPC URL (default: RISKDESK_RPC_URL)")
    feed.add_argument("--max-age", type=int, default=3600, help="seconds (default 3600)")
    feed.set_defaults(func=cmd_feed)

    findings = sub.add_parser("findings", help="list recorded findings, newest first")
    findings.add_argument("--limit", type=int, default=50)
    findings.set_defaults(func=cmd_findings)

    for name, func, target in (
        ("market", cmd_market, "Morpho Blue market id (bytes32)"),
        ("vault", cmd_vault, "MetaMorpho or Morpho Vault V2 address"),
    ):
        reader = sub.add_parser(
            name,
            help=f"read a {name}'s configuration from chain state as schema JSON",
            epilog="exit status: 0 read, 2 no RPC URL, 3 the read failed",
        )
        reader.add_argument("target", help=target)
        reader.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
        reader.add_argument("--rpc", help="JSON-RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
        reader.add_argument("--block", type=int, help="block to read at (default: latest)")
        reader.add_argument("--record", help="save every RPC request and answer to this file")
        reader.set_defaults(func=func)

    scan = sub.add_parser(
        "scan",
        help="read the largest listed markets and vaults at one block and count RPC requests",
        epilog="exit status: 0 all read, 1 some failed, 2 no RPC URL, 3 discovery failed",
    )
    scan.add_argument("--chain-id", type=int, required=True)
    scan.add_argument("--rpc", help="JSON-RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    scan.add_argument("--block", type=int)
    scan.add_argument("--markets", type=int, default=50)
    scan.add_argument("--vaults", type=int, default=0)
    scan.add_argument("--out", help="write each document to <out>/<chain id>/")
    scan.set_defaults(func=cmd_scan)

    oracle = sub.add_parser(
        "check-oracle",
        help="classify each market's oracle and flag unsafe price sources (offline)",
        epilog="exit status: 0 nothing at or above --fail-on, 1 findings, 3 unreadable document",
    )
    oracle.add_argument("documents", nargs="+", help="market documents from `riskdesk market`")
    oracle.add_argument(
        "--fail-on",
        choices=SEVERITIES,
        default="medium",
        help="lowest severity that exits 1",
    )
    oracle.set_defaults(func=cmd_check_oracle)

    history = sub.add_parser(
        "feed-history",
        help="read a price feed's recent updates from chain state as schema JSON",
        epilog="exit status: 0 read or cached, 2 no RPC URL, 3 read failed or bad input",
    )
    history.add_argument("feeds", nargs="*", help="feed addresses")
    history.add_argument(
        "--market",
        action="append",
        help="a market document: read every feed of its oracle",
    )
    history.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    history.add_argument("--block", type=int, help="pin to this block (default: latest)")
    history.add_argument("--rpc", help="RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    history.add_argument("--days", type=int, default=30, help="how far back to read")
    history.add_argument("--out", help="cache directory: <out>/<chain id>/feed-<address>.json")
    history.add_argument("--refresh", action="store_true", help="re-read feeds already cached")
    history.set_defaults(func=cmd_feed_history)

    liveness = sub.add_parser(
        "check-liveness",
        help="flag feeds that are stale, stopped, or follow market hours (offline)",
        epilog="exit status: 0 nothing at or above --fail-on, 1 findings, 3 unreadable document",
    )
    liveness.add_argument("documents", nargs="+", help="market documents from `riskdesk market`")
    liveness.add_argument(
        "--histories",
        required=True,
        help="the cache directory `feed-history --out` wrote",
    )
    liveness.add_argument(
        "--fail-on",
        choices=SEVERITIES,
        default="medium",
        help="lowest severity that exits 1",
    )
    liveness.set_defaults(func=cmd_check_liveness)

    token_commands = (
        (
            "token-control",
            "check-control",
            "token",
            "--controls",
            "read who can upgrade, administer, mint or freeze a token as schema JSON",
            "flag collateral that one key can upgrade, mint or freeze (offline)",
            cmd_token_control,
            cmd_check_control,
        ),
        (
            "token-backing",
            "check-backing",
            "backing",
            "--backings",
            "read what a token converts into, layer by layer, as schema JSON",
            "flag collateral with a long, looping or bridged backing chain (offline)",
            cmd_token_backing,
            cmd_check_backing,
        ),
    )
    for (
        read_name,
        check_name,
        prefix,
        flag,
        read_help,
        check_help,
        *funcs,
    ) in token_commands:
        reads = sub.add_parser(
            read_name,
            help=read_help,
            epilog="exit status: 0 read or cached, 2 no RPC URL, 3 read failed or bad input",
        )
        reads.add_argument("tokens", nargs="*", help="token addresses")
        reads.add_argument(
            "--market",
            action="append",
            help="a market document: read its collateral token",
        )
        reads.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
        reads.add_argument("--block", type=int, help="pin to this block (default: latest)")
        reads.add_argument("--rpc", help="RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
        reads.add_argument(
            "--out", help=f"cache directory: <out>/<chain id>/{prefix}-<address>.json"
        )
        reads.add_argument("--refresh", action="store_true", help="re-read tokens already cached")
        if read_name == "token-control":
            reads.add_argument(
                "--role-events",
                action="store_true",
                help="also replay RoleGranted and RoleRevoked events since deployment: finds "
                "roles with no getter; one log request per 10,000 blocks, needs an archive node",
            )
        reads.set_defaults(func=funcs[0])

        checks = sub.add_parser(
            check_name,
            help=check_help,
            epilog="exit status: 0 nothing at or above --fail-on, 1 findings, 3 unreadable document",
        )
        checks.add_argument("documents", nargs="+", help="market documents from `riskdesk market`")
        checks.add_argument(
            flag,
            dest="cache",
            required=True,
            help=f"the cache directory `{read_name} --out` wrote",
        )
        checks.add_argument(
            "--fail-on",
            choices=SEVERITIES,
            default="medium",
            help="lowest severity that exits 1",
        )
        checks.set_defaults(func=funcs[1])

    supply = sub.add_parser(
        "token-supply",
        help="read a token's recent mints and burns from its Transfer logs as schema JSON",
        epilog="exit status: 0 read or cached, 2 no RPC URL, 3 read failed or bad input",
    )
    supply.add_argument("tokens", nargs="*", help="token addresses")
    supply.add_argument(
        "--market", action="append", help="a market document: read its collateral token"
    )
    supply.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    supply.add_argument("--block", type=int, help="pin to this block (default: latest)")
    supply.add_argument("--rpc", help="RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    supply.add_argument("--hours", type=int, default=24, help="how far back to read")
    supply.add_argument("--out", help="cache directory: <out>/<chain id>/supply-<address>.json")
    supply.add_argument("--refresh", action="store_true", help="re-read tokens already cached")
    supply.set_defaults(func=cmd_token_supply)

    supplied = sub.add_parser(
        "check-supply",
        help="flag a large mint, fast supply change or unbounded mint role (offline)",
        epilog="exit status: 0 nothing at or above --fail-on, 1 findings, 3 unreadable document",
    )
    supplied.add_argument("documents", nargs="+", help="market documents from `riskdesk market`")
    supplied.add_argument(
        "--supplies",
        dest="cache",
        required=True,
        help="the cache directory `token-supply --out` wrote",
    )
    supplied.add_argument("--controls", help="the cache directory `token-control --out` wrote")
    supplied.add_argument("--backings", help="the cache directory `token-backing --out` wrote")
    supplied.add_argument(
        "--fail-on",
        choices=SEVERITIES,
        default="medium",
        help="lowest severity that exits 1",
    )
    supplied.set_defaults(func=cmd_check_supply)

    quote = sub.add_parser(
        "market-quote",
        help="quote the sale of a market's collateral for its loan token on Uniswap v3",
        epilog="exit status: 0 read or cached, 2 no RPC URL, 3 read failed or bad input",
    )
    quote.add_argument("markets", nargs="*", help="market ids")
    quote.add_argument(
        "--market",
        action="append",
        help="a market document: quote this market (repeatable)",
    )
    quote.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    quote.add_argument("--block", type=int, help="pin to this block (default: latest)")
    quote.add_argument("--rpc", help="RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    quote.add_argument("--out", help="cache directory: <out>/<chain id>/quote-<market id>.json")
    quote.add_argument("--refresh", action="store_true", help="re-read markets already cached")
    quote.set_defaults(func=cmd_market_quote)

    leave = sub.add_parser(
        "check-exit",
        help="flag markets lenders cannot leave, or where liquidation pays little (offline)",
        epilog="exit status: 0 nothing at or above --fail-on, 1 findings, 3 unreadable document",
    )
    leave.add_argument("documents", nargs="+", help="market documents from `riskdesk market`")
    leave.add_argument(
        "--vaults",
        help="a `scan --out` directory: every <chain id>/vault-*.json in it is used",
    )
    leave.add_argument("--quotes", help="the cache directory `market-quote --out` wrote")
    leave.add_argument(
        "--fail-on",
        choices=SEVERITIES,
        default="medium",
        help="lowest severity that exits 1",
    )
    leave.set_defaults(func=cmd_check_exit)

    backtest = sub.add_parser(
        "backtest",
        help="run every check on the stored backtest documents and write the scoreboard",
        description="Offline. Reads <directory>/cases.json and the documents beside it, "
        "writes <directory>/scoreboard.json and, with --page, the Markdown page.",
    )
    backtest.add_argument("directory", help="the backtest directory (tests/snapshots/backtest)")
    backtest.add_argument("--page", help="write the Markdown scoreboard to this file")
    backtest.set_defaults(func=cmd_backtest)

    report = sub.add_parser(
        "report",
        help="run every check on one market's documents and write a draft report (offline)",
        description="Reads market-<id>.json and the feed, token, backing, supply, quote and "
        "stress documents beside it. The report is a draft until `approve` records a reviewer.",
    )
    report.add_argument("directory", help="the directory the reading commands wrote into")
    report.add_argument("market_id", help="the market id")
    report.add_argument("--out", help="write the report here (default: standard output)")
    report.add_argument("--generated-at", help="ISO time to record (default: now, UTC)")
    report.set_defaults(func=cmd_report)

    gather = sub.add_parser(
        "collect",
        help="read every document of one market at one block; optionally write the draft report",
        description="Reads the market, each feed's update history, the collateral token's "
        "control, backing and supply documents and a sale quote, all at one block. "
        "A read that fails stops the run: no document and no report is written.",
        epilog="exit status: 0 read, 2 no RPC URL, 3 a read failed and nothing was written",
    )
    gather.add_argument("market_id", help="Morpho Blue market id (bytes32)")
    gather.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    gather.add_argument("--out", required=True, help="directory to write the documents into")
    gather.add_argument("--rpc", help="JSON-RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    gather.add_argument("--block", type=int, help="block to read at (default: latest)")
    gather.add_argument(
        "--report",
        help="also write the draft report here; {block} is replaced by the block read",
    )
    gather.add_argument("--generated-at", help="ISO time to record (default: now, UTC)")
    gather.set_defaults(func=cmd_collect)

    again = sub.add_parser(
        "refresh",
        help="read every stored market again and write a draft report for each",
        description="For each market under the reports directory: read every document at "
        "one block per chain and write reports/<chain>/<market>/<block>.json as a draft. "
        "A market whose read fails gets no draft. A stored report is never replaced.",
        epilog="exit status: 0 every market read, 1 some markets not read, 3 none read",
    )
    again.add_argument("reports", nargs="?", default="reports", help="the reports directory")
    again.add_argument("--documents", required=True, help="directory for the documents read")
    again.add_argument("--rpc", help="JSON-RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    again.add_argument("--block", type=int, help="block to read at (default: latest)")
    again.add_argument("--generated-at", help="ISO time to record (default: now, UTC)")
    again.set_defaults(func=cmd_refresh)

    approve = sub.add_parser(
        "approve",
        help="record a person's approval of a report; only approved reports are published",
    )
    approve.add_argument("reports", nargs="+", help="report files, rewritten in place")
    approve.add_argument("--reviewer", help="who read and approves the reports")
    approve.add_argument(
        "--dry-run", action="store_true", help="show what changed and approve nothing"
    )
    approve.add_argument("--note", help="a note to keep with the approval")
    approve.add_argument("--at", help="ISO time of the approval (default: now, UTC)")
    approve.set_defaults(func=cmd_approve)

    explain_ = sub.add_parser(
        "explain",
        help="ask the analyst model to word a report's findings (calls a model provider)",
        description="Adds an explanation to each report file. The model sees the findings "
        "with every chain string masked, has no tool, and its answer is kept only if every "
        "number, address and claim it states is in the report items it cites. An explained "
        "report is a draft: a person approves it.",
        epilog="exit status: 0 explained, 1 an answer was rejected twice and dropped, "
        "2 no provider key, 3 unreadable report or provider failure",
    )
    explain_.add_argument("reports", nargs="+", help="report files, rewritten in place")
    explain_.add_argument("--model", help="model id (default: RISKDESK_ANALYST_MODEL)")
    explain_.set_defaults(func=cmd_explain)

    evaluate = sub.add_parser(
        "eval-analyst",
        help="run the analyst on the fixed eval cases and write the results",
        epilog="exit status: 0 every target met, 1 a target missed, 2 no provider key, "
        "3 unreadable cases",
    )
    evaluate.add_argument("cases", help="the cases file")
    evaluate.add_argument("--out", required=True, help="where to write the results JSON")
    evaluate.add_argument("--model", help="analyst model id")
    evaluate.add_argument("--grader", help="grader model id")
    evaluate.add_argument("--record", help="save every model answer to this file")
    evaluate.add_argument("--replay", help="answer from this recording: no network, no key")
    evaluate.add_argument("--generated-at", help="ISO time to record (default: now, UTC)")
    evaluate.set_defaults(func=cmd_eval_analyst)

    site = sub.add_parser(
        "site",
        help="write the static site and JSON tree for the approved reports (offline)",
        description="Publishes only reports that `approve` recorded and that did not change "
        "since. Drafts are left out and named on standard error.",
    )
    site.add_argument("reports", help="the directory of report files")
    site.add_argument("--out", required=True, help="the directory to write the site into")
    site.add_argument("--scoreboard", help="the backtest scoreboard.json to publish with it")
    site.add_argument("--generated-at", help="ISO time to record (default: now, UTC)")
    site.add_argument("--verification", help="records from `verify-reports` to show per report")
    site.set_defaults(func=cmd_site)

    checked = sub.add_parser(
        "verify-reports",
        help="re-execute every read of every approved report and keep one record per report",
        description="Writes <out>/<chain>/<market>/<block>.json for each approved report: "
        "verified, different, or not_verified when a read could not be made.",
        epilog="exit status: 0 all verified, 1 a report differs, 2 unreadable input, "
        "3 a report could not be verified",
    )
    checked.add_argument("reports", nargs="?", default="reports", help="the reports directory")
    checked.add_argument("--out", required=True, help="directory for the records")
    checked.add_argument(
        "--rpc",
        help="archive RPC URL for every chain (default: RISKDESK_RPC_URL_<chain id>)",
    )
    checked.add_argument(
        "--pace",
        type=float,
        default=0.0,
        help="seconds to wait between requests (default 0)",
    )
    checked.add_argument("--at", help="ISO time to record (default: now, UTC)")
    checked.set_defaults(func=cmd_verify_reports)

    mcp = sub.add_parser(
        "mcp",
        help="serve the approved reports to an agent over the Model Context Protocol",
        description="A read-only MCP server on standard input and output. It serves only "
        "reports that `approve` recorded and that did not change since, holds no key and "
        "calls no model. With RISKDESK_RPC_URL_<chain id> or RISKDESK_RPC_URL set, "
        "read_market, read_vault and assess_market read that chain now; without one they "
        "answer from the stored reports and say so.",
        epilog="exit status: 0 the client closed the connection, 3 the reports cannot be read",
    )
    mcp.add_argument("reports", nargs="?", default="reports", help="the directory of report files")
    mcp.add_argument(
        "--offline",
        action="store_true",
        help="read no chain, even when an RPC URL is set",
    )
    mcp.add_argument("--mandate", help="the agent's mandate (JSON) for check_move")
    mcp.add_argument("--alerts", help="the change watch's outbox (JSON lines) for check_move")

    guard = sub.add_parser(
        "check-move",
        help="check a deposit or borrow against an agent's mandate and the market's findings",
        description="Answers go, ask (a person decides) or stop, with every check and its "
        "evidence. With an RPC URL for the chain it assesses the market now; otherwise it "
        "uses the newest approved report under --reports. A vault needs an RPC URL.",
        epilog="exit status: 0 go, 1 ask, 2 stop, 3 unreadable mandate, reports or move",
    )
    guard.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    aim = guard.add_mutually_exclusive_group(required=True)
    aim.add_argument("--market", help="market id (bytes32)")
    aim.add_argument("--vault", help="vault address")
    guard.add_argument("--action", choices=["deposit", "borrow"], required=True)
    guard.add_argument("--amount", required=True, help="base units of the token spent")
    guard.add_argument("--collateral", default="0", help="for a borrow: collateral held")
    guard.add_argument("--debt", default="0", help="for a borrow: debt already owed")
    guard.add_argument("--mandate", required=True, help="the mandate file (JSON)")
    guard.add_argument("--reports", default="reports", help="the approved reports directory")
    guard.add_argument("--alerts", help="the change watch's outbox (JSON lines)")
    guard.add_argument("--offline", action="store_true", help="read no chain")
    guard.add_argument("--at", help="ISO time to judge report and alert age (default: now)")
    guard.set_defaults(func=cmd_check_move)

    simulate = sub.add_parser(
        "simulate-move",
        help="make a deposit on a fork, apply stress scenarios, report the agent's exit",
        description="On a fork of one block, an account with no key supplies the amount to "
        "the market; the stress runner then applies each scenario. Reports the deposit's "
        "loss, what can be withdrawn at once, the debt the liquidator could not clear and "
        "the sale slippage. With --mandate, also the go, ask or stop verdict on them.",
        epilog="exit status: 0 go (or no mandate), 1 ask, 2 stop or no RPC URL, 3 the "
        "simulation did not run",
    )
    simulate.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    simulate.add_argument("--market", required=True, help="market id (bytes32)")
    simulate.add_argument("--amount", required=True, help="base units of the loan token")
    simulate.add_argument("--scenario", action="append", help="scenario name or file (repeat)")
    simulate.add_argument("--block", type=int, help="fork block (default: latest)")
    simulate.add_argument("--rpc", help="archive JSON-RPC URL (default: RISKDESK_RPC_URL_<chain>)")
    simulate.add_argument("--recording", help="answer from this recording instead of a node")
    simulate.add_argument("--engine", choices=["revm", "anvil"], default="revm")
    simulate.add_argument("--sim", help="path to lendprint-sim (default: the repository build)")
    simulate.add_argument("--mandate", help="judge the result against this mandate")
    simulate.set_defaults(func=cmd_simulate_move)

    guarded = sub.add_parser(
        "backtest-guard",
        help="ask check-move about a deposit into every backtest market; write the result",
        description="Offline. Builds each backtest market's report from the stored documents "
        "and asks the guard about a deposit of 100,000 loan tokens. Writes guard.json into "
        "the directory and, with --page, the Markdown page.",
    )
    guarded.add_argument("directory", help="the backtest directory (tests/snapshots/backtest)")
    guarded.add_argument("--mandate", required=True, help="the mandate file (JSON)")
    guarded.add_argument("--page", help="write the Markdown page to this file")
    guarded.add_argument("--generated-at", help="ISO time to record (default: now, UTC)")
    guarded.set_defaults(func=cmd_backtest_guard)

    queued = sub.add_parser(
        "queued",
        help="find a vault's queued changes, run each on a fork, alert with its effect",
        description="Reads a MetaMorpho vault's pending timelock, guardian and caps and its "
        "queued market removals, runs each change on a fork of the block at the time it can "
        "run, reads the vault again on the fork and reports what changes. Nothing is sent to "
        "a real network.",
        epilog="exit status: 0 nothing queued, 1 alerts, 2 no RPC URL, 3 the read failed",
    )
    queued.add_argument("vault", help="vault address")
    queued.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    queued.add_argument("--block", type=int, help="block to read (default: latest)")
    queued.add_argument("--rpc", help="archive JSON-RPC URL (default: RISKDESK_RPC_URL_<chain>)")
    queued.add_argument(
        "--pace", type=float, default=0.0, help="least seconds between two requests to the node"
    )
    queued.add_argument("--record", help="save every answer of the node to this file")
    queued.add_argument("--replay", help="answer from this recording: no network")
    queued.add_argument("--engine", choices=["revm", "anvil"], default="revm")
    queued.add_argument("--sim", help="path to lendprint-sim (default: the repository build)")
    queued.add_argument("--anvil", help="path to anvil (default: PATH)")
    queued.add_argument("--reports", default="reports", help="approved reports, for a new market")
    queued.add_argument(
        "--scan-blocks",
        type=int,
        default=216_000,
        help="how far back to look for SubmitCap and SubmitMarketRemoval (default: 30 days)",
    )
    queued.add_argument("--markdown", help="also write the alerts as Markdown to this file")
    queued.add_argument("--outbox", help="append the alerts as JSON lines, for check-move --alerts")
    queued.set_defaults(func=cmd_queued)
    mcp.set_defaults(func=cmd_mcp)

    report_schema = sub.add_parser("report-schema", help="print the market report JSON Schema")
    report_schema.set_defaults(func=cmd_report_schema)

    stress = sub.add_parser(
        "stress",
        help="replay price, feed and liquidity shocks on a local fork of one market",
        description="Forks the chain at --block with Anvil, applies each scenario, liquidates "
        "what pays and sells the collateral on Uniswap v3 inside the fork. Nothing is sent to "
        "a real network: the fork reads through a local relay that refuses every write.",
        epilog="exit status: 0 results written, 2 no RPC URL, 3 run failed or bad input",
    )
    stress.add_argument("market", help="market id")
    stress.add_argument("--chain-id", type=int, required=True, help="1 Ethereum, 8453 Base")
    stress.add_argument("--block", type=int, required=True, help="the block to fork")
    stress.add_argument(
        "--scenario",
        action="append",
        help=f"a built-in name or a scenario file (repeatable; default: {', '.join(STANDARD_SCENARIOS)})",
    )
    stress.add_argument(
        "--vault", action="append", help="report the loss of this vault (repeatable)"
    )
    stress.add_argument("--out", required=True, help="results directory")
    stress.add_argument("--rpc", help="archive RPC URL (default: RISKDESK_RPC_URL_<chain id>)")
    stress.add_argument(
        "--pace",
        type=float,
        default=0.0,
        help="least seconds between two requests to the node",
    )
    stress.add_argument("--record", help="save every answer of the node to this file")
    stress.add_argument("--replay", help="answer from this recording: no network")
    stress.add_argument("--anvil", help="path of the anvil binary (default: on PATH)")
    stress.add_argument(
        "--engine",
        choices=["anvil", "revm"],
        default="anvil",
        help="the fork: anvil (the reference) or revm (lendprint-sim, in process)",
    )
    stress.add_argument("--sim", help="path to lendprint-sim (default: the repository build)")
    stress.add_argument(
        "--workers",
        type=int,
        default=1,
        help="revm engines running at once; 0 is one per core (default: 1)",
    )
    stress.set_defaults(func=cmd_stress)

    watched = sub.add_parser(
        "watch",
        help="keep reports as snapshots and alert on what changed since the one before (offline)",
        description="Each report is kept, unchanged, under SNAPSHOTS/<chain>/<market>/<block>.json "
        "and compared with the snapshot before it. Alerts go to RISKDESK_OUTBOX and "
        "RISKDESK_WEBHOOK_URL. Exit 0: nothing new; 1: an alert was sent; 3: the run failed, "
        "and that is sent too.",
    )
    watched.add_argument("reports", nargs="+", help="market reports, drafts or approved")
    watched.add_argument("--snapshots", required=True, help="the directory that keeps snapshots")
    watched.add_argument(
        "--min-severity",
        choices=SEVERITIES,
        default="medium",
        help="alerts under this severity are recorded, not sent (default: medium)",
    )
    watched.add_argument(
        "--move",
        type=float,
        default=watch.MOVE_FRACTION,
        help="report supply or borrow that moved by more than this fraction (default: 0.25)",
    )
    watched.add_argument("--at", help="ISO time to record (default: now, UTC)")
    watched.add_argument(
        "--issues",
        help="write one Markdown file per alert sent here: a title line, then a body",
    )
    watched.add_argument("--snapshots-url", help="where the snapshots are published, for links")
    watched.set_defaults(func=cmd_watch)

    verify = sub.add_parser(
        "verify",
        help="re-execute every evidence read in a document against a node and compare",
    )
    verify.add_argument("documents", nargs="+", help="documents the readers wrote, as JSON files")
    verify.add_argument(
        "--rpc",
        help="archive RPC URL for every chain (default: RISKDESK_RPC_URL_<chain id>)",
    )
    verify.add_argument(
        "--pace",
        type=float,
        default=0.0,
        help="seconds to wait between requests (default 0)",
    )
    verify.add_argument(
        "--calls",
        action="store_true",
        help="print each read as a JSON line (chain, block, target, calldata) and make none",
    )
    verify.set_defaults(func=cmd_verify)

    schema = sub.add_parser("schema", help="print the market configuration JSON Schema")
    schema.set_defaults(func=cmd_schema)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args, Settings.from_env())
    return code


if __name__ == "__main__":
    raise SystemExit(main())
