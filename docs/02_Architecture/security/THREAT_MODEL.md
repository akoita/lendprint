# Threat model: the risk desk and the agents around it

For a reviewer who wants to know what an attacker can make the risk desk do, and for
anyone changing code near a network client, a workflow or an agent. It covers the Python
risk desk, its MCP server, its workflows and the developer agents that work in this
repository. The lending contracts have their own
[formal specification](FORMAL_SPECIFICATION.md).

This is an internal threat model, **not an external audit**. The analyst agent is
designed in [the agent ADR](../architecture/ADR-ANALYST-AGENT.md) and described on
[its feature page](../../features/risk-monitoring/analyst-agent.md).

## What is worth attacking

| Asset | Why it matters |
|---|---|
| The content of a published report | A reader acts on it. A false "no finding" is the worst outcome |
| The approval step | It is the only thing between a draft and the site |
| The RPC and model provider keys | They cost money and are rate-limited; they hold no funds |
| The repository and its CI | A change here changes every later report |

There is no signing key, no wallet and no user fund anywhere in this system. An attacker
cannot steal what does not exist, so the model is about **integrity of reports** and
**misuse of the tools**, not custody.

## Boundaries

```mermaid
flowchart LR
    subgraph untrusted[Attacker can write here]
        chain[(Chain state:<br/>names, symbols, URIs,<br/>revert reasons)]
        web[Web pages]
        deps[Packages, actions,<br/>plugins]
    end
    subgraph desk[Risk desk process]
        reader[Readers:<br/>read-only JSON-RPC] --> docs[Documents<br/>with evidence]
        docs --> checks[Deterministic checks]
        checks --> draft[Draft report]
    end
    chain -->|eth_call, storage, code, logs| reader
    draft -->|a person reads it| approve[Approval:<br/>reviewer + content hash]
    approve --> site[Static site and JSON]
    approve --> mcp[MCP server]
    mcp -->|result + untrusted pointers| agent[A caller's agent]
    deps -. pinned, reviewed .-> desk
    web -. never fetched .-> desk
```

Chain state crosses into the process as data. Nothing in the process executes it or
renders it as markup. The analyst model receives the findings with chain text replaced
by tokens.

## What each attacker can and cannot do

### An attacker who controls a token name, a symbol or any other chain string

| They can | They cannot | Held by |
|---|---|---|
| Put any text in a report field that quotes the chain | Turn it into markup on the site | Every chain string is HTML-escaped; `tests/unit/test_site.py` builds a site from a `<script>` symbol |
| Have that text returned by the MCP server | Have it returned unmarked, or break the message framing | `untrusted.pointers` lists every string that carries it; output is one ASCII JSON line; `tests/unit/test_mcp_server.py` |
| Deploy a contract that answers reads with lies | Change what a check concludes from a given answer | Checks are pure functions of the documents; `riskdesk verify` shows the answer was the chain's |
| Make a read revert, hang or return garbage | Make that pass as "no finding" | A rule that cannot be decided is reported as unevaluated, with the reason |
| Write instructions for a model in a token name | Reach the analyst model, or change a finding | Chain strings and their words are masked before the model sees anything; `tests/unit/test_analyst.py` feeds a hostile symbol. Limit: a piece cut inside a word would pass |
| Get a model to state a false number or address | Have it published | Every number, address and token must be in a cited item; checked at generation, approval and publication |

The marking tells a caller where chain text is. A caller that pastes a whole MCP result
into its own prompt can still be steered by it. That risk is the caller's, and the
[MCP server page](../../features/risk-monitoring/mcp-server.md) says so.

### An attacker who controls a web page

The risk desk fetches no web page. Its only HTTP clients are the JSON-RPC client, the
Morpho API client that lists markets, and the optional findings webhook.
`scripts/checks/check_guardrails.py` fails when any other module imports a network
library. The Morpho API can lie about which markets exist; it cannot supply a value a
check uses, because sizes and configuration are read on chain.

### An attacker who controls a dependency

| Dependency | Pinned by | Checked in CI | What is left |
|---|---|---|---|
| Python packages | `uv.lock`, a SHA-256 per file; installs use `--locked` | Every locked file has a hash, none comes from git | A malicious release that a reviewed lock update lets in |
| GitHub Actions | Full commit SHA | Every `uses:` is a 40-character commit | The pinned commit itself |
| Container images | Version tag | No missing or `latest` tag | A tag can be moved; images are not pinned by digest |
| Foundry | Version and SHA-256 of the archive | `check_toolchain_pins.py` | none known |
| Agent plugins (`agent-toolkit`) | Marketplace `ref` is a commit, in `.claude/settings.json` | The `ref` is a 40-character commit | Needs Claude Code 2.1.324 or later; other agents (Codex, Gemini) install the toolkit their own way and are not pinned here |

A compromised package runs with the process's rights. It could read the RPC URL from the
environment and send it anywhere: CI has no egress filter. It could not sign anything,
because there is no key to find.

### An attacker who controls the node the desk reads

A node can answer anything. The desk does not detect a lying node. The control is that
every claim carries its evidence, and anyone can repeat the reads on a node they trust
with `riskdesk verify`.

## Controls

| Control | Status | Where it is enforced |
|---|---|---|
| No signing key | Enforced | `check_guardrails.py`: no signing library imported or declared, no key-shaped variable read, no key-shaped name in a workflow, workflow secrets limited to an allowlist |
| A network client cannot write | Enforced | `JsonRpc` refuses any method outside `READ_ONLY_METHODS` before sending; `tests/integration/test_read_only_rpc.py` proves it against an Anvil that would accept the transaction |
| Writes only to a fork on this machine | Enforced | `JsonRpc(local_fork=True)` rejects a non-loopback URL; only `src/riskdesk/stress/fork.py` may pass it; the fork reads through a relay that forwards reads only. The `revm` engine (`sim/`, `lendprint-sim`) keeps every write in its own memory, opens no port, and refuses any upstream but `http://127.0.0.1:<port>` (the relay) |
| Only listed modules open a connection | Enforced | `check_guardrails.py`, list `NETWORK_MODULES` |
| Pinned dependencies | Enforced | `check_guardrails.py`, `check_toolchain_pins.py` |
| Secrets never committed | Enforced | gitleaks in pre-commit and CI |
| Error messages never print an RPC URL | Enforced | `tests/unit/test_jsonrpc.py` |
| Chain text is data on the site and in MCP results | Enforced | escaping and `untrusted.pointers`, tests above |
| MCP server refuses tools and arguments it does not declare | Enforced | `tests/unit/test_mcp_server.py` |
| Only an approved, unchanged report is published or served | Enforced | content hash at approval; `tests/unit/test_site.py`, `tests/unit/test_mcp_server.py` |
| Analyst agent: tool allowlist enforced by the runtime | Enforced | `Runtime.call` raises `ToolRefused`; the analyst declares no tool; `tests/unit/test_analyst.py` |
| Analyst agent: every stated number, address and token is in a cited item, or the explanation is dropped | Enforced | `src/riskdesk/explanation.py`, at generation, approval and publication |
| Analyst agent: audit log of model, prompt version, input and output hashes, tokens and verdict | Enforced | one JSON line per call in `RISKDESK_AUDIT_LOG` |
| Secrets and a tripwire value never go into a request or come back in an answer | Enforced | `Runtime.call` checks both directions; a hit sends nothing or discards the answer |
| Logs out of the agent's reach | By design | the agent has no file, shell or network tool; the runtime writes the log |
| Egress allowlist for agent jobs | Not built | GitHub-hosted runners do not filter egress; see limits |

## Limits

- **Approval is not a signature.** It is a reviewer's name and a hash in a file. Anyone
  who can merge to `main` can approve. Who may merge is the real control.
- **No egress filter in CI.** A compromised dependency could exfiltrate an RPC URL.
  CI holds no model provider key: the eval is replayed from a recording there.
- **The validator checks numbers, addresses and tokens, not meaning.** A model can still
  write a misleading sentence. A person reads every explanation before approval.
- **Images are pinned by tag, not digest.**
- **A lying node is not detected**, only made checkable.
- **The guardrails check reads source text.** It catches an import or a variable name,
  not a determined author who hides one. Review is still required.
- **Developer agents** (Claude Code and others working in this repository) hold the
  developer's rights. `AGENTS.md` tells them what needs the owner's approval; nothing in
  this repository enforces it.

### Workflow secrets

| Secret | Used by | What it can do |
|---|---|---|
| `GITHUB_TOKEN` | every workflow | What each job's `permissions` grant. `refresh.yml` may push a branch, open a pull request, start CI on it and push the branch `verification`. `watch.yml` may push the branch `watch-snapshots` and open issues |
| `RISKDESK_ARCHIVE_RPC_URL_1` | `refresh.yml`, `watch.yml` | Read Ethereum state through an archive node. It holds no funds and signs nothing. A leak costs the node's request quota until the key is rotated |

## When you change something

| You are | Do this |
|---|---|
| Adding a module that talks to the network | Add it to `NETWORK_MODULES` with its purpose, and to the web-page section above |
| Adding a secret to a workflow | Add it to `ALLOWED_SECRETS`, say here what it can do |
| Adding a JSON-RPC method | Add it to `READ_ONLY_METHODS` only if it reads |
| Updating the agent plugins | Change `ref` in `.claude/settings.json` to the reviewed commit |
| Giving the analyst agent a tool | Update the ADR first: the design is that it has none |
| Changing the analyst's prompt, schema or masking | Run `riskdesk eval-analyst` for real and store the result; the test suite fails until you do |
