# Lendprint

**A read-only risk desk for on-chain lending markets. For each market it answers three
questions, and every answer can be checked again against the chain.**

[![CI](https://github.com/akoita/lendprint/actions/workflows/ci.yml/badge.svg)](https://github.com/akoita/lendprint/actions/workflows/ci.yml)
![Solidity](https://img.shields.io/badge/Solidity-0.8.30-363636?logo=solidity&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**[Read the published reports](https://akoita.github.io/lendprint/)**

![The report page for the cbBTC/USDC market on Morpho: chain, block, rule set, approver and the first finding](docs/assets/report-cbbtc-usdc.png)

## The three questions

| Question | What it reads | Method, and what it cannot see |
|---|---|---|
| **Price:** what is the price resting on? | The oracle down to each feed, and every feed's update history | [Price](docs/features/risk-monitoring/price.md) |
| **Control:** who can change it? | Who can upgrade, mint or freeze the collateral, what it converts into, how its supply moved | [Control](docs/features/risk-monitoring/control.md) |
| **Exit:** can you get out? | What can be withdrawn, who supplies the market, whether selling the collateral repays the debt | [Exit](docs/features/risk-monitoring/exit.md) |

## One finding, with its evidence

From the approved report on the cbBTC/USDC market on Morpho (Ethereum, block 26,675,140),
stored in [`reports/`](reports/README.md):

> **`control.single_key_freeze`, medium.** cbBTC: the control path of blacklister ends at
> `0x5130bf38bf5342aa06cc79b8cc198cce832b01af`: an address with no code: one private key,
> or a custody or MPC wallet whose signing policy the chain does not show. Whoever holds
> it can pause transfers or block an address alone, which can stop a liquidation.

The finding points at `/documents/control/controllers/4/account` in the same file, which
holds the two chain reads it rests on:

| Read | At | Answer |
|---|---|---|
| `blacklister()` | the cbBTC token, `0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf` | `0x5130bf38…b01af` |
| `eth_getCode` | `0x5130bf38…b01af` | no code |

Anyone with an archive node can make every read in the report again and compare:

```bash
export RISKDESK_RPC_URL_1=<Ethereum archive RPC URL>
uv run riskdesk verify reports/1/0x64d65c9a2d91c36d56fbc42d69e979335320169b3df63bf92789e2c8883fcc64/26675140.json
# exit 0: every answer matches; exit 1: a difference, listed
```

The finding is medium, not high, because the chain cannot show whether that address is
one key or a custody wallet. The desk says what it read and where its sight ends.

## Try it in one minute

No key, no node and no network: the five approved reports are in the repository. You
need Python 3.13 with [uv](https://docs.astral.sh/uv/) and `make`.

```bash
git clone https://github.com/akoita/lendprint.git && cd lendprint
uv sync --locked
make site                       # builds the report pages and JSON into site/
python3 -m http.server -d site  # then open http://localhost:8000
```

`uv run riskdesk --help` lists every command. The
[risk desk README](src/riskdesk/README.md) covers reading a live market.

## How it works

```mermaid
flowchart LR
    chain["Ethereum, Base<br/>(read-only JSON-RPC)"] --> docs["Documents:<br/>every field cites its read"]
    docs --> checks["Six offline checks"]
    checks --> report["Market report (JSON)"]
    report --> person["A person approves it"]
    person --> site["Static site and JSON"]
    person --> mcp["MCP server for agents"]
    report -. "riskdesk verify" .-> chain
```

## Does it work?

- **Backtest:** every check runs on five past incidents, a week before each, and on 50
  markets with no known incident. The
  [scoreboard](docs/features/risk-monitoring/backtest-scoreboard.md) publishes both
  runs, the misses and the rules changed after the first run.
- **Stress:** the [stress runner](docs/features/risk-monitoring/stress-runner.md)
  replays price falls on a fork of a market and compares itself with the December 2026
  fall, where it sold far less than real liquidators did.
- **Proofs:** twelve properties of the lending market are machine-checked on the
  deployed code and six on a summarised build; the ones not proved are
  [listed](docs/02_Architecture/security/FORMAL_SPECIFICATION.md).

## The lending market

An isolated market in Solidity: suppliers lend a loan token, borrowers post collateral, and
unsafe positions are liquidated. Prices come from Chainlink feeds behind checks for
staleness, bounds and L2 sequencer downtime. It is the desk's local test target and a
reference for what the desk reads on other markets.

```mermaid
flowchart LR
    S["Supplier"] -->|supply, withdraw| M["LendingMarket"]
    B["Borrower"] -->|collateral, borrow, repay| M
    L["Liquidator"] -->|liquidate above liquidation LTV| M
    M -->|price| O["ChainlinkOracle"]
    O -->|checked reads| F["Chainlink feeds + sequencer feed"]
    M -->|borrow rate| R["KinkRateModel"]
```

Run its tests with [Foundry](https://getfoundry.sh):

```bash
git submodule update --init --recursive
cd contracts/cross-chain && forge test
```

## Where to look

| Path | What you will find |
|---|---|
| [`contracts/cross-chain/`](contracts/cross-chain/) | The lending market in `src/lending/` and its Foundry tests: unit, fuzz and stateful invariants; a CCIP example in `src/examples/` |
| [`src/riskdesk/`](src/riskdesk/README.md) | The risk desk: one Python package and CLI. Readers, six checks, the stress runner, reports, the MCP server and the analyst agent |
| [`reports/`](reports/README.md) | Five approved market reports as JSON |
| [`docs/features/`](docs/features/README.md) | Every feature with its status, where it runs and how to test it |
| [`AGENTS.md`](AGENTS.md) | Coding standards, architecture boundaries and quality gates |
| [Vision](docs/01_Foundation/VISION.md), [strategy](docs/01_Foundation/STRATEGY.md), [roadmap](docs/01_Foundation/ROADMAP.md) | The direction every change is checked against |
| [QUICKSTART.md](QUICKSTART.md), [TESTING.md](TESTING.md) | The local stack and the test strategy |

## Status and limits

- **No external security audit.** The contracts are not deployed to any public network
  and must not hold real funds. See [SECURITY.md](SECURITY.md).
- **Reports are automated analysis, not advice.** The desk holds no key and reads Morpho
  markets on Ethereum and Base only. Each [method page](docs/features/risk-monitoring.md)
  lists what it cannot see.
- **The [report site](https://akoita.github.io/lendprint/) is static.** It shows the five approved reports and is
  rebuilt from the repository weekly, with no chain access.
- **Analyst agent:** measured on 11 stored cases with a model as grader; no person has
  spot-checked the grades.
- **The guard for agents (`check-move`) does not catch a stolen key or a forged
  cross-chain message.** It reports the structure that makes one dangerous, and asks a
  person; it cannot see the event coming. It missed 2 of the 5 past incidents this way:
  [what it does not catch](docs/features/risk-monitoring/check-move.md#what-the-guard-does-not-catch).
- Every feature and its status: [docs/features/README.md](docs/features/README.md).

## Feedback

Lendprint is a personal project by [Aboubakar Koïta](https://github.com/akoita). It does
not take pull requests. Questions, corrections and ideas are welcome as
[issues](https://github.com/akoita/lendprint/issues). Report vulnerabilities privately as
described in [SECURITY.md](SECURITY.md).

## Earlier work

Lendprint grew out of Fusion Prime, a broad prototype of a cross-chain prime brokerage:
fourteen backend services, bridges, SDKs and a web app. What was removed is listed in the
[feature catalogue](docs/features/README.md#removed). Its contracts, with the tests that
reproduce each flaw found in them, are on the
[`v0-breadth-archive`](https://github.com/akoita/lendprint/tree/v0-breadth-archive)
branch. The first design as a whole is public at
[`fusion-prime-core`](https://github.com/akoita/fusion-prime-core).

## License

[MIT](LICENSE).
