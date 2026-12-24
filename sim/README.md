# lendprint-sim

A fork of one block, executed in process on [revm](https://github.com/bluealloy/revm).
The [stress runner](../docs/features/risk-monitoring/stress-runner.md#two-fork-engines)
drives it instead of Anvil with `--engine revm`, and `check-move` uses it to simulate a
deposit.

```bash
make sim    # cargo build --locked --release; Rust version in ../.tool-versions
```

It reads chain state only from the local read-only relay (`--upstream
http://127.0.0.1:<port>`), keeps every write in memory, and answers one JSON command per
line on standard input: `call`, `send`, `storage`, `set_storage`, `set_code`,
`set_balance`, `block`, `skip`, `snapshot`, `revert`, `stats`. The Python side is
`src/riskdesk/stress/revm_fork.py`.
