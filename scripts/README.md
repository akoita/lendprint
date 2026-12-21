# Scripts

For a contributor looking for the script behind a `make` target. Prefer the `make` target:
`make help` lists them all. Run scripts from the repository root.

| Script | Used by | Purpose |
|---|---|---|
| `check.sh` | `make check`, `make check-all` | The pre-PR quality gate (what CI runs) |
| `checks/check_docs_policy.py`, `checks/check_toolchain_pins.py`, `checks/check_no_backup_files.py` | `check.sh`, CI | Docs policy, toolchain pin and backup-file checks |
| `ci/install_foundry.sh` | CI, nightly and release workflows | Installs the pinned Foundry from its release tarball, checked against a SHA-256 |
| `test/run_pytest_with_summary.sh` | CI | Runs pytest and writes a job summary |
| `test/mutate_lending_market.py` | By hand (see its docstring) | Mutation testing of `LendingMarket.sol` |
| `setup/check-ports.sh` | `make local-check-ports` | Finds host port collisions before `make local-full` |
| `setup/start-anvil-networks.sh`, `setup/check-multichain-health.sh`, `setup/stop-anvil-networks.sh` | `make local-multichain*` | Multi-chain local Anvil |
| `setup-pre-commit.sh` | `make setup-pre-commit` | Installs the pre-commit hooks |

Every script here is called by a `make` target, CI or another script, except the mutation
runner, which is run by hand. Cloud deploy scripts
live in
[`fusion-prime-iac`](https://github.com/akoita/fusion-prime-iac).
