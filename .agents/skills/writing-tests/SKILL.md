---
name: writing-tests
description: |
  How to write and run tests in Lendprint: real at the boundary under test and pure
  inside (Anvil, local HTTP servers), the test layers, concrete stubs instead of MagicMock, the
  mock-documentation policy, pytest markers, and the bounded-wait helpers. Use this skill whenever adding or
  modifying any Python test, or when a test is flaky, skipped, or hitting a live service.
  Do NOT use for Solidity/Foundry tests — see the contract-testing skill.
version: 2.0.0
allowed-tools: Read Edit Bash Grep Glob
metadata:
  author: akoita
---
# Writing tests (Lendprint)

## Philosophy — real at the boundary under test, pure inside
Test each fact once, at the lowest layer that can prove it. Domain logic is tested on plain
values with no I/O. Where a test crosses a boundary, it uses the real thing on the other
side, never a mock of it. The layers and the workflow-test rules are in
`docs/05_Processes/testing/README.md`; read it before adding a test that spans the chain
and the risk desk.

| Boundary under test | Use |
|---|---|
| Blockchain / RPC | Anvil started by the test (`anvil_url`), contracts deployed with `forge create` |
| SQLite store | A real file under `tmp_path` |
| Webhook | A local `http.server` started by the test |
| Contract accounting | Foundry, not Python (see `contract-testing`) |
| Cloud-only SaaS | Mock **only** when no local substitute exists — and document why |

Chain fixtures live in `tests/integration/conftest.py` (`anvil_url`, `deploy_aggregator`).
They fail the test, never skip it, when `anvil` or `forge` is missing. `src/riskdesk/domain/` must
stay stdlib-only; `tests/unit/test_domain_is_pure.py` enforces it.

## Hard conventions

1. **Concrete stubs, not `MagicMock`/`AsyncMock`, for internal interfaces.** A hand-written
   class that implements the port catches signature drift; a mock hides it.
   ```python
   # BAD — hides drift, asserts nothing real
   clock = MagicMock()
   # GOOD — a concrete class that implements the Clock port
   class FixedClock:
       def __init__(self, now: datetime): self._now = now
       def now(self) -> datetime: return self._now
   ```
2. **Every remaining `unittest.mock` usage carries `# MOCK: <reason>`** naming the external
   resource that has no local substitute. Undocumented mocks are rejected in review.
3. **No bare `time.sleep()` in tests.** Poll a condition with `tests/common/waiting.py`
   (`wait_until`). A repo guard (`tests/guards/test_no_bare_sleep.py`) fails CI on the literal
   `time.sleep(` anywhere under `tests/`.
4. **Build the world, don't find it.** A test never targets a deployed environment or reads
   service URLs and contract addresses from the environment. It starts what it needs. Only
   a test that needs real network state (an archive RPC) is marked `e2e_live` and skips
   unless `E2E_LIVE=1`, with a skip reason naming the missing config.
5. **A skip must be loud.** `pytest.ini` sets `-ra`; if a test can't run, its reason must say
   exactly what to configure. Silent skips are how this suite rotted for months.
6. **Assert exact outcomes through public interfaces.** No "accept any of these statuses",
   no printed warning in place of a failure, no SQL into another component's database.

## Markers
`unit` · `integration` · `e2e_live` (needs `E2E_LIVE=1`). `--strict-markers` rejects any other.

## Running
```bash
uv run pytest tests/guards        # repo guards
uv run pytest tests/unit          # risk desk unit tests
uv run pytest tests/integration   # against Anvil (needs anvil and forge)
```

CI reports coverage of `src/riskdesk/` with `--cov=riskdesk`. It is measured, not gated.

## Running the wider suite
```bash
make test                                        # risk desk, then contracts
pre-commit run --all-files                       # formatting + lint + guards
```
Contract tests are separate — see the `contract-testing` skill.
