# ADR: one analyst agent behind deterministic checks

- **Status**: Accepted and built. How to run it and what was measured:
  [analyst agent](../../features/risk-monitoring/analyst-agent.md).
- **Date**: 2026-12-21
- **Roadmap**: milestone D "Open" in the [roadmap](../../01_Foundation/ROADMAP.md)
- **Threats it answers**: the [risk desk threat model](../security/THREAT_MODEL.md)

## Decision

A model words the findings. It never produces one.

1. **Deterministic reader.** Readers turn chain state at one block into documents. Each
   value carries the read that produced it.
2. **Deterministic checks.** Rules are pure functions of the documents. They decide what
   is a finding, its severity and what could not be evaluated.
3. **One analyst agent.** It receives the report's structured content and returns a
   typed explanation: a summary, a rationale per finding, what would change the
   assessment, open questions. It has no tool.
4. **Citations or nothing.** Every number, address and factual claim in its output must
   resolve to a field of the report. A validator drops an output that does not.
5. **A person approves.** A report is a draft until a named reviewer approves it. Only
   approved, unchanged reports reach the site and the MCP server.

```mermaid
flowchart LR
    chain[(Chain)] --> reader[Reader] --> docs[Documents + evidence]
    docs --> checks[Checks] --> findings[Findings, severities,<br/>unevaluated rules]
    findings --> analyst[Analyst agent:<br/>no tool, structured input]
    analyst --> validator{Every fact<br/>cites the report?}
    validator -- no --> dropped[Dropped]
    validator -- yes --> draft[Draft with explanation]
    findings --> draft
    draft --> person[A person approves] --> published[Site, JSON, MCP server]
```

## Why

| Option | Why not |
|---|---|
| A model reads the chain and writes the report | Its facts cannot be re-executed, and a token name can steer it |
| Several agents (reader, risk, reviewer) | More prompts to attack and to evaluate; no fact a check cannot already produce |
| No model at all | Accepted as the fallback: the report is complete without the explanation |
| A model with a web or RPC tool | A fetched page or a contract string becomes an instruction path |

The cost of this design is that the agent cannot notice a risk no rule describes. That
is accepted: a new risk becomes a new rule, which the backtest then measures.

## Consequences

- A report is publishable with no model call. The explanation is an addition, and a
  failed or dropped explanation never blocks or changes the findings.
- The severity shown is the check's. The agent may order and explain, not re-grade.
- The agent's input holds no text from the chain: every chain string and each of its
  words is replaced by a token, and rendering puts the text back.
- The model provider sits behind a port. Model id, prompt version and parameters are
  stored with each output.
- The agent's quality is measured by an eval set stored in the repository, with clean
  markets where the right answer is "nothing found".

## Guardrails this design needs

| Guardrail | State |
|---|---|
| No signing key, read-only network clients, pinned dependencies | Built, checked in CI |
| Chain text marked as data | Built for the site and the MCP server |
| Runtime tool allowlist (empty for the analyst), audit log, tripwire secret | Built |
| Citation validator with a fabricated-number test | Built |
| Prompt-injection test with a hostile token name | Built: a unit test and one eval case |

## Revisit when

- A finding class needs judgement no rule can state.
- The eval shows explanations mislead more often than they help.
