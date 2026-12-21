# Lendprint

**A read-only risk desk for on-chain lending markets, and the lending market it was
built on. For each market it answers three questions, and every answer can be checked
again against the chain.**

[![CI](https://github.com/akoita/lendprint/actions/workflows/ci.yml/badge.svg)](https://github.com/akoita/lendprint/actions/workflows/ci.yml)
![Solidity](https://img.shields.io/badge/Solidity-0.8.30-363636?logo=solidity&logoColor=white)
![Tested with Foundry](https://img.shields.io/badge/tested%20with-Foundry-FFDB1C)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

> **Status (December 2026):** the desk reads Morpho markets on Ethereum and Base and
> holds no key. Its reports are automated analysis, not advice, and the report site is
> not deployed yet. The contracts have had **no external security audit** and must not
> hold real funds. See [SECURITY.md](SECURITY.md).

## What the desk answers

| Question | What it reads | Method, and what it cannot see |
|---|---|---|
| **Price:** what is the price resting on? | The oracle down to each feed, and every feed's update history | [Price](docs/features/risk-monitoring/price.md) |
| **Control:** who can change it? | Who can upgrade, mint or freeze the collateral, what it converts into, how its supply moved | [Control](docs/features/risk-monitoring/control.md) |
| **Exit:** can you get out? | What can be withdrawn, who supplies the market, whether selling the collateral repays the debt | [Exit](docs/features/risk-monitoring/exit.md) |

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

### One finding, with its evidence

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

### Does it work?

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

## Start here

| You are… | Read this first | Time |
|---|---|---|
| Reading a market report | [Published reports](docs/features/risk-monitoring/published-reports.md), then the three method pages above | 10 min |
| Connecting an agent | [MCP server](docs/features/risk-monitoring/mcp-server.md) | 5 min |
| A software or smart-contract engineer | [For engineers](#for-engineers) | 10 min |
| Looking for a security issue to report | [SECURITY.md](SECURITY.md) | 1 min |

## Direction

The [vision](docs/01_Foundation/VISION.md), [strategy](docs/01_Foundation/STRATEGY.md)
and [roadmap](docs/01_Foundation/ROADMAP.md) set the direction, and every change is
checked against them. The four roadmap milestones are built. Opening the repository and
deploying the report site are the owner's remaining steps.

## What the project covers

Lendprint is a solo project by [Aboubakar Koïta](https://github.com/akoita).
It covers:

- **Smart-contract engineering:** share-based lending accounting, oracle checks,
  liquidations with explicit bad debt, and stateful invariants in Solidity and Foundry.
- **Security thinking:** a [self-audit of the original vault](docs/02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md)
  with a test for every finding, and a public list of what is still unaudited.
- **Off-chain risk tooling:** a Python risk desk with a pure domain core, evidence on
  every field, tests against a real Anvil chain, and a published false-positive rate.
- **Guarded use of language models:** an [analyst agent](docs/features/risk-monitoring/analyst-agent.md)
  that words findings and never creates them, with a citation check, an eval set and a
  [threat model](docs/02_Architecture/security/THREAT_MODEL.md).
- **Engineering judgment:** an honest audit of what worked, then a deliberate decision to cut
  scope instead of adding features. The hard rules in [AGENTS.md](AGENTS.md) record why.
- **AI-assisted delivery:** coding agents work this repository under written standards,
  quality gates and reviewable pull requests.

## For engineers

### Quick start

You need [Foundry](https://getfoundry.sh), Python 3.13 with [uv](https://docs.astral.sh/uv/) and `make`. Docker is optional.

```bash
git clone https://github.com/akoita/lendprint.git && cd lendprint
git submodule update --init --recursive

cd contracts/cross-chain && forge test && cd -   # contract suite, no Docker needed
make check                                       # the pre-PR gate (what CI runs)
uv sync --locked && uv run riskdesk --help        # the risk desk CLI
make local-full                                  # Anvil + risk desk via Docker Compose
```

[QUICKSTART.md](QUICKSTART.md) covers the local stack and its common problems.
[TESTING.md](TESTING.md) explains the test strategy.

### The lending market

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

### Where to look

| Path | What you will find |
|---|---|
| [`contracts/cross-chain/`](contracts/cross-chain/) | The lending market in `src/lending/` and its Foundry tests: unit, fuzz and stateful invariants; a CCIP example in `src/examples/` |
| [`src/riskdesk/`](src/riskdesk/README.md) | The risk desk: one Python package and CLI. Readers, six checks, the stress runner, reports, the MCP server and the analyst agent |
| [`reports/`](reports/README.md) | Five approved market reports as JSON |
| [`docs/features/`](docs/features/README.md) | Every feature with its status, where it runs and how to test it |
| [`AGENTS.md`](AGENTS.md) | Coding standards, architecture boundaries and quality gates |

### Honest status

- **Contracts:** one isolated lending market, tested locally and in CI; not deployed to any
  public network. The original vault it replaces had design flaws, written up with a test for
  each in the [self-audit](docs/02_Architecture/security/SELF_AUDIT_ORIGINAL_VAULT.md).
- **Cross-chain:** out of the core by decision ([ADR](docs/02_Architecture/architecture/ADR-CROSS-CHAIN-SCOPE.md)).
  A small CCIP example runs on two local chains in CI.
- **Risk desk:** Morpho only. It reads the 50 largest markets and their vaults on
  Ethereum and Base; five reports are approved and stored. Each
  [method page](docs/features/risk-monitoring.md) lists what the desk cannot see.
- **Published reports:** the static site builds locally with `make site`; it is not
  deployed.
- **Analyst agent:** measured on 11 stored cases with a model as grader; no person has
  spot-checked the grades.
- **No web app and no off-chain liquidation bot.**
- **Security:** no external audit; the self-audit above is the author's own review. Do not
  use with real funds.
- **Feature by feature:** [docs/features/README.md](docs/features/README.md).

### Feedback

This is a personal project and it does not take pull requests. Questions, corrections
and ideas are welcome as [issues](https://github.com/akoita/lendprint/issues). Report
vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## Earlier work

Lendprint grew out of Fusion Prime, a broad prototype of a cross-chain prime brokerage:
fourteen backend services, bridges, SDKs and a web app. What was removed is listed in the
[feature catalogue](docs/features/README.md#removed). Its contracts, with the tests that
reproduce each flaw found in them, are on the
[`v0-breadth-archive`](https://github.com/akoita/lendprint/tree/v0-breadth-archive)
branch. The first design as a whole is public at
[`fusion-prime-core`](https://github.com/akoita/fusion-prime-core).

## License

[MIT](LICENSE). Cloud infrastructure lives in a separate private repository.
