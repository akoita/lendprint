# Repo-level tests

For a contributor running or adding Python tests. The risk desk's tests live here; contract
tests live in `contracts/cross-chain/test/`.
Where each kind of test belongs is set out in the
[testing strategy](../docs/05_Processes/testing/README.md).

| Folder | Holds | Runs in CI |
|---|---|---|
| `unit/` | Risk desk unit tests: pure domain, CLI, SQLite store, notifiers | Yes, `riskdesk` job |
| `integration/` | Risk desk against a real Anvil chain, with a test aggregator deployed by `forge create` | Yes, `riskdesk` job |
| `snapshots/` | Recorded Morpho chain state replayed by `unit/test_morpho_snapshots.py`, and `record.py` to re-record it | Yes, through `unit/` |
| `live/` | One live Morpho read per chain; skips loudly unless `E2E_LIVE=1` | No, by hand |
| `guards/` | Checks that keep the suite honest: no bare sleeps, no live service URLs, no cloud delivery config, no unflagged mock oracle in a deploy script | Yes, in the `riskdesk` job |
| `common/` | `waiting.py`, the bounded wait helper | Imported only |

Run them:

```bash
uv sync --locked
uv run pytest                    # everything; integration needs anvil and forge on PATH
uv run pytest tests/guards       # guards only
```

Expected result: every test passes. A missing `anvil` or `forge` fails the integration
tests with the binary's name; it never skips them.

